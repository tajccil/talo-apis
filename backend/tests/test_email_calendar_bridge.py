"""Email → calendar explicit workflow — no invented times."""
from datetime import datetime

from app.automation import collect_service, email_calendar_bridge
from app.models.conversation import Conversation

NOW = datetime(2026, 7, 19, 9, 0)

EMAILS = [
    {"message_id": "m1", "from": "Natalie <n@x.com>", "subject": "Q3 planning sync",
     "date": "2026-07-18", "thread_id": "t1"},
    {"message_id": "m2", "from": "HR <hr@x.com>", "subject": "Deadline: BRD review",
     "date": "2026-07-19", "thread_id": "t2"},
]
# Ambient email subject that must NOT steal an explicit fresh create.
CORTEX_EMAIL = {
    "message_id": "m-cortex",
    "from": "Dev <dev@x.com>",
    "subject": "Cortex ongoing development and QA testing",
    "date": "2026-07-18",
    "thread_id": "t-cortex",
}

PHOENIX_CREATE = (
    'I\'d like to create a new calendar event called "Project Phoenix Review" '
    "tomorrow from 3:00 PM to 4:00 PM."
)


def test_extract_supported_fields_no_time_invention():
    fields = email_calendar_bridge.extract_supported_fields(EMAILS[0])
    assert fields["title"] == "Q3 planning sync"
    assert fields["source_email_id"] == "m1"
    assert "startDate" not in fields
    assert "startTime" not in fields
    assert "attendees" not in fields


def test_explicit_fresh_create_not_email_to_calendar_ask():
    assert email_calendar_bridge.is_explicit_fresh_calendar_create(PHOENIX_CREATE)
    assert email_calendar_bridge.is_email_to_calendar_ask(PHOENIX_CREATE) is False
    assert email_calendar_bridge.is_email_to_calendar_ask(
        "Add that email to my calendar",
    )
    assert email_calendar_bridge.is_email_to_calendar_ask("add this to my calendar")
    # Explicit email reference still bridges even with create phrasing.
    assert email_calendar_bridge.is_email_to_calendar_ask(
        'create a calendar event from that email called "X"',
    )


def test_bridge_rejection_detector():
    assert email_calendar_bridge.is_email_calendar_bridge_rejection(
        "No, I don't want to create an event from an email",
    )
    assert email_calendar_bridge.is_email_calendar_bridge_rejection(
        "not from the email — create something new",
    )
    assert email_calendar_bridge.is_email_calendar_bridge_rejection(
        "tomorrow at 3",
    ) is False


def test_ambiguous_list_asks_which_email(app, make_user):
    user = make_user()
    conv = Conversation(user_id=str(user.id), title="t").save()
    Conversation.objects(id=conv.id).update_one(
        set__email_context={"results": EMAILS, "total": 2},
    )
    r = collect_service.collect(
        user, app.config, "add it to my calendar",
        state={}, now=NOW, conversation_id=str(conv.id),
    )
    assert r.get("reply") == "clarify_email_for_calendar"
    assert "Which email" in (r.get("message") or "")


def test_selected_email_seeds_create_hitl(app, make_user):
    user = make_user()
    conv = Conversation(user_id=str(user.id), title="t").save()
    Conversation.objects(id=conv.id).update_one(
        set__email_context={"results": EMAILS, "total": 2},
    )
    r = collect_service.collect(
        user, app.config,
        "add the second email to my calendar",
        state={}, now=NOW, conversation_id=str(conv.id),
    )
    assert r.get("intent") == "create_calendar_event"
    assert r.get("complete") is False
    collected = r.get("collected") or (r.get("state") or {}).get("collected") or {}
    assert collected.get("title") == "Deadline: BRD review"
    assert collected.get("source_email_id") == "m2"
    assert "startDate" not in collected or not collected.get("startDate")
    assert "Which day" in (r.get("ask") or r.get("message") or "")
    # Link preserved on calendar_context
    ctx = (r.get("state") or {}).get("calendar_context") or {}
    assert ctx.get("source_email", {}).get("message_id") == "m2"


def test_single_email_bare_it(app, make_user):
    user = make_user()
    conv = Conversation(user_id=str(user.id), title="t").save()
    Conversation.objects(id=conv.id).update_one(
        set__email_context={"results": [EMAILS[0]]},
    )
    r = collect_service.collect(
        user, app.config, "add this to my calendar",
        state={}, now=NOW, conversation_id=str(conv.id),
    )
    assert r.get("intent") == "create_calendar_event"
    assert (r.get("collected") or {}).get("source_email_id") == "m1"


def test_explicit_create_ignores_ambient_email_context(app, make_user):
    """Fresh create with title+times must not seed from a prior listed email."""
    user = make_user()
    conv = Conversation(user_id=str(user.id), title="t").save()
    Conversation.objects(id=conv.id).update_one(
        set__email_context={"results": [CORTEX_EMAIL], "total": 1},
    )
    r = collect_service.collect(
        user, app.config, PHOENIX_CREATE,
        state={}, now=NOW, conversation_id=str(conv.id),
    )
    assert r.get("intent") == "create_calendar_event"
    ask = (r.get("ask") or r.get("message") or "")
    assert "from that email" not in ask.lower()
    assert "Cortex ongoing" not in ask
    collected = r.get("collected") or (r.get("state") or {}).get("collected") or {}
    assert "Project Phoenix Review" in (collected.get("title") or "")
    assert collected.get("source_email_id") in (None, "")
    assert not collected.get("source_email")
    # Date/time filled from the utterance (not left asking which day from email).
    assert collected.get("startDate")
    assert collected.get("startTime")


def test_add_that_email_still_bridges(app, make_user):
    user = make_user()
    conv = Conversation(user_id=str(user.id), title="t").save()
    Conversation.objects(id=conv.id).update_one(
        set__email_context={"results": [CORTEX_EMAIL], "total": 1},
    )
    r = collect_service.collect(
        user, app.config, "Add that email to my calendar",
        state={}, now=NOW, conversation_id=str(conv.id),
    )
    assert r.get("intent") == "create_calendar_event"
    collected = r.get("collected") or {}
    assert collected.get("title") == CORTEX_EMAIL["subject"]
    assert collected.get("source_email_id") == "m-cortex"
    assert "from that email" in (r.get("ask") or r.get("message") or "").lower()


def test_correction_abandons_email_calendar_bridge(app, make_user):
    user = make_user()
    conv = Conversation(user_id=str(user.id), title="t").save()
    Conversation.objects(id=conv.id).update_one(
        set__email_context={"results": [CORTEX_EMAIL], "total": 1},
    )
    r1 = collect_service.collect(
        user, app.config, "add this to my calendar",
        state={}, now=NOW, conversation_id=str(conv.id),
    )
    assert r1.get("intent") == "create_calendar_event"
    assert (r1.get("collected") or {}).get("source_email_id") == "m-cortex"
    state = r1.get("state") or {
        "intent": r1["intent"],
        "collected": r1.get("collected") or {},
        "asked": ["startDate"],
        "calendar_context": {"source_email": (r1.get("collected") or {}).get("source_email")},
    }

    r2 = collect_service.collect(
        user, app.config,
        "No, I don't want to create an event from an email. "
        'Create a new calendar event called "Project Phoenix Review" '
        "tomorrow from 3:00 PM to 4:00 PM.",
        state=state, now=NOW, conversation_id=str(conv.id),
    )
    assert r2.get("intent") == "create_calendar_event"
    collected = r2.get("collected") or (r2.get("state") or {}).get("collected") or {}
    assert "Project Phoenix Review" in (collected.get("title") or "")
    assert collected.get("source_email_id") in (None, "")
    assert "Cortex ongoing" not in (collected.get("title") or "")
    assert "from that email" not in (r2.get("ask") or r2.get("message") or "").lower()
