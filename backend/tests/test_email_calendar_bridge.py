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


def test_extract_supported_fields_no_time_invention():
    fields = email_calendar_bridge.extract_supported_fields(EMAILS[0])
    assert fields["title"] == "Q3 planning sync"
    assert fields["source_email_id"] == "m1"
    assert "startDate" not in fields
    assert "startTime" not in fields
    assert "attendees" not in fields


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
