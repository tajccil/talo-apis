"""Routing regressions for two read-vs-write misclassifications:

Bug 1 — "get me the contact list" is a LIST-contacts intent, not a name search.
Bug 2 — "who am I meeting today?" / "with whom do I have a meeting?" / "do I have
        meetings today?" are calendar READS, not create/availability requests.

The fixes live in the existing routing layer (``calendar_flow.classify_calendar_intent``
adds a read-query branch; ``intent_router``/``intent_schemas`` gain a list-contacts
route/schema), so these assert both the pure classification AND the end-to-end
``collect()`` behaviour (correct tool + friendly listing + empty-state), while
guarding that genuine create/list behaviour is unchanged.
"""
from __future__ import annotations

from datetime import datetime

from app.automation import calendar_flow, collect_service, intent_router
from app.integrations.core import scope_registry
from app.integrations.google.calendar_connector import CalendarConnector
from app.integrations.google.contacts_connector import ContactsConnector

NOW = datetime(2026, 7, 21, 9, 0)


# ----------------------------------------------------------------------
# Classification layer (deterministic, no connectors)
# ----------------------------------------------------------------------

def test_meeting_read_questions_classify_as_list_not_create():
    for msg in (
        "Who am I meeting today?",
        "With whom do I have a meeting today?",
        "Do I have meetings today?",
        "Am I meeting anyone tomorrow?",
        "Any meetings today?",
    ):
        assert calendar_flow.classify_calendar_intent(msg) == "calendar_list_events", msg


def test_genuine_calendar_writes_still_classify_as_create_or_cancel():
    # Regression guard: the read branch must not swallow real writes.
    assert calendar_flow.classify_calendar_intent("schedule a meeting tomorrow at 4pm") == "calendar_create_event"
    assert calendar_flow.classify_calendar_intent("book a meeting with bob@x.com") in (
        "calendar_create_event", "meet_create_meeting",
    )
    assert calendar_flow.classify_calendar_intent("cancel my meeting today") == "calendar_cancel_event"
    assert calendar_flow.classify_calendar_intent("move my meeting to 5pm") == "calendar_update_event"


def test_plain_calendar_list_still_classifies_as_list():
    # "what's on my calendar" is a list already and must stay one (unchanged).
    assert calendar_flow.classify_calendar_intent("what's on my calendar today") == "calendar_list_events"


def test_contact_list_routes_to_list_tool_not_search():
    for msg in ("Get me the contact list", "Show my contacts", "list my contacts", "all my contacts"):
        top = intent_router.route(msg)["suggestions"][0]["tool"]
        assert top == "contacts_list_contacts", msg


def test_named_contact_lookup_still_searches():
    # A specific-person lookup keeps the search tool (needs a query).
    assert intent_router.route("find John's contact")["suggestions"][0]["tool"] == "contacts_search_contacts"
    assert intent_router.route("search my contacts for Alex")["suggestions"][0]["tool"] == "contacts_search_contacts"


# ----------------------------------------------------------------------
# End-to-end through collect(): correct tool + friendly answer + empty-state
# ----------------------------------------------------------------------

def _connect(connect_account, user):
    connect_account(user, scope_registry.scopes_for("contacts") + scope_registry.scopes_for("calendar"))


def _events(monkeypatch, events):
    monkeypatch.setattr(CalendarConnector, "execute_read_action",
                        lambda self, action, params=None: {"events": events, "count": len(events)})


def _contacts(monkeypatch, contacts):
    monkeypatch.setattr(ContactsConnector, "execute_read_action",
                        lambda self, action, params=None: {"contacts": contacts, "count": len(contacts)})


def test_collect_meeting_read_lists_who_and_when(app, make_user, connect_account, monkeypatch):
    user = make_user()
    _connect(connect_account, user)
    _events(monkeypatch, [
        {"summary": "Team Standup", "start": {"dateTime": "2026-07-21T10:00:00"},
         "attendees": [{"displayName": "Rizwan", "email": "rizwan@x.com"}]},
        {"summary": "Client Review", "start": {"dateTime": "2026-07-21T15:00:00"},
         "attendees": [{"displayName": "John", "email": "john@x.com"}]},
    ])
    for msg in ("Who am I meeting today?", "With whom do I have a meeting today?", "Do I have meetings today?"):
        r = collect_service.collect(user, app.config, msg, state={}, now=NOW)
        assert r["reply"] == "calendar_read", (msg, r)
        assert "2 meetings" in r["message"], msg
        assert "Team Standup" in r["message"] and "Rizwan" in r["message"], msg
        # Never the create/availability flow.
        assert r.get("reply") not in ("free_time", "schedule_conflict")
        assert "which time" not in r["message"].lower()


def test_collect_meeting_read_empty_state(app, make_user, connect_account, monkeypatch):
    user = make_user()
    _connect(connect_account, user)
    _events(monkeypatch, [])
    r = collect_service.collect(user, app.config, "Do I have meetings today?", state={}, now=NOW)
    assert r["reply"] == "calendar_read"
    assert "don't have any meetings scheduled for today" in r["message"]
    assert "add something to your calendar" in r["message"].lower()


def test_collect_contact_list_lists_contacts(app, make_user, connect_account, monkeypatch):
    user = make_user()
    _connect(connect_account, user)
    _contacts(monkeypatch, [
        {"display_name": "Rizwan A", "email": "rizwan@x.com"},
        {"display_name": "John B", "email": "john@x.com"},
    ])
    r = collect_service.collect(user, app.config, "Get me the contact list", state={}, now=NOW)
    assert r["reply"] == "contacts_list", r
    assert "Rizwan A" in r["message"] and "john@x.com" in r["message"]
    assert "2 contacts" in r["message"]


def test_collect_contact_list_empty_state(app, make_user, connect_account, monkeypatch):
    user = make_user()
    _connect(connect_account, user)
    _contacts(monkeypatch, [])
    r = collect_service.collect(user, app.config, "Show my contacts", state={}, now=NOW)
    assert r["reply"] == "contacts_list"
    assert r["message"] == "I couldn't find any contacts."


def test_collect_meeting_read_does_not_enter_create_flow(app, make_user, connect_account, monkeypatch):
    """The reported symptom: a meeting-read must never produce an availability /
    'which time works for you?' create prompt."""
    user = make_user()
    _connect(connect_account, user)
    _events(monkeypatch, [])
    r = collect_service.collect(user, app.config, "Who am I meeting today?", state={}, now=NOW)
    assert r.get("intent") not in ("create_meeting", "create_calendar_event")
    assert r.get("tool") not in ("meet_create_meeting", "calendar_create_event")
