"""Pins the exact false-positive phrases traced back to the "always fetches
calendar events" bug, so this class of regression can't silently return.

Root causes fixed (see the module docstrings touched for detail):
- ``calendar_flow.classify_calendar_intent``'s loose "today"/"on" fallback,
  which matched almost any message mentioning a day and the word "on".
- ``collect_service._detect_tool``'s second, unconditional call to that same
  function, which could clobber an already-correct LLM/router answer.
- ``intent_router``'s bare-substring "agenda" rule outranking the email rules.
- ``collect_service._fallback_tool_for_unconnected_tasks``, which silently
  swapped an unconnected Tasks request for a calendar fetch.
"""
from __future__ import annotations

from datetime import datetime

from app.automation import calendar_flow, collect_service, intent_router
from app.integrations.google import registry as google_registry
from app.integrations.google.calendar_connector import _rrule_from_recurrence
from app.integrations.microsoft.outlook_calendar_connector import _build_recurrence


def test_agenda_in_an_email_routes_to_gmail_not_calendar():
    routed = intent_router.route("send an email to bob@example.com with the meeting agenda")
    assert routed["suggestions"][0]["tool"] == "gmail_send_message"


def test_incidental_mention_of_email_does_not_trigger_a_gmail_search():
    """Same bug class as the calendar fallback, for Gmail: the bare word
    "email"/"mail" used to fire gmail_search_messages on ANY message
    containing it, even a pure statement with no inbox-check intent."""
    for phrase in ("email me the details later", "I'll send you my mail address"):
        routed = intent_router.route(phrase)
        tool = routed["suggestions"][0]["tool"] if routed["matched"] else None
        assert tool != "gmail_search_messages", phrase


def test_genuine_inbox_check_phrases_still_match_gmail():
    for phrase in ("check my email", "search my mail for invoices", "any new email from Bob?"):
        routed = intent_router.route(phrase)
        assert routed["suggestions"][0]["tool"] == "gmail_search_messages", phrase


def test_send_email_about_a_meeting_is_not_calendar():
    """A "send an email" sub-task that merely *mentions* a meeting must not be
    hijacked by the create/meet calendar branches -- the words "meet" (a cue)
    and "scheduled" (contains the create verb "schedule") used to route it to
    calendar_create_event, so the email step failed asking for a start/end time
    instead of the recipient's address."""
    for phrase in (
        "Send an email regarding the client meet scheduled for today, 2026-07-14",
        "send a mail about the sync",
        "email bob about the meeting",
        "draft an email to the team regarding the 3pm call",
    ):
        assert calendar_flow.classify_calendar_intent(phrase) is None, phrase


def test_send_email_about_a_meeting_routes_to_gmail():
    routed = intent_router.route(
        "Send an email regarding the client meet scheduled for today, 2026-07-14"
    )
    assert routed["suggestions"][0]["tool"] == "gmail_send_message"


def test_unrelated_message_with_today_and_on_is_not_calendar():
    """The exact false positive the investigation found: no calendar noun,
    no create verb -- just "today" + the extremely common word "on"."""
    assert calendar_flow.classify_calendar_intent("what do I owe on my credit card today") is None


def test_turn_on_the_lights_tomorrow_is_not_calendar():
    assert calendar_flow.classify_calendar_intent("turn on the lights tomorrow") is None


def test_genuine_calendar_phrases_still_match():
    """The fix must not overcorrect -- these are unambiguously calendar reads."""
    assert calendar_flow.classify_calendar_intent("what's on my calendar today") == "calendar_list_events"
    assert calendar_flow.classify_calendar_intent("what do I have today") == "calendar_list_events"
    assert calendar_flow.classify_calendar_intent("what's my agenda for next week") == "calendar_list_events"


def test_detect_tool_never_overrides_an_already_resolved_non_calendar_tool(app, monkeypatch):
    """Regression for the old trailing, unconditional calendar_flow override:
    a message that used to accidentally match the loose fallback must not
    clobber a tool the router/LLM already resolved correctly."""
    from app.automation import intent_router as ir

    # "on" + "today" alone used to trigger the removed loose fallback; make
    # sure a message shaped like that, but which the router resolves to
    # something else, keeps the router's answer.
    monkeypatch.setattr(
        ir, "route",
        lambda text, limit=3: {"instruction": text, "matched": True,
                                "suggestions": [{"tool": "weather_current", "matched_keywords": [], "params": {}}]},
    )
    tool = collect_service.detect_tool_for_text(app.config, "what's the weather on my trip today")
    assert tool == "weather_current"


# --- multi-match / no-match message format --------------------------------

class _FakeConnector:
    def __init__(self, user, events):
        self._events = events

    def execute_read_action(self, action, params):
        return {"events": self._events, "count": len(self._events)}


def test_multiple_matches_are_numbered_with_date_and_time(app, make_user, monkeypatch):
    user = make_user()
    events = [
        {"id": "e1", "summary": "Client Meeting", "start": {"dateTime": "2026-07-06T14:00:00"}},
        {"id": "e2", "summary": "Client Meeting", "start": {"dateTime": "2026-07-07T11:00:00"}},
    ]
    monkeypatch.setattr(google_registry, "get_connector", lambda key, u: _FakeConnector(u, events))

    resolved, error = calendar_flow.resolve_event_by_title(
        user, {"title": "Client Meeting"}, datetime(2026, 7, 1), action="cancel",
    )
    assert resolved is None
    assert "1. Client Meeting — Monday 2:00 PM" in error
    assert "2. Client Meeting — Tuesday 11:00 AM" in error
    assert "Which one would you like to cancel?" in error


def test_no_match_offers_to_create_instead(app, make_user, monkeypatch):
    user = make_user()
    monkeypatch.setattr(google_registry, "get_connector", lambda key, u: _FakeConnector(u, []))

    resolved, error = calendar_flow.resolve_event_by_title(
        user, {"title": "Nonexistent Meeting"}, datetime(2026, 7, 1), action="cancel",
    )
    assert resolved is None
    assert "couldn't find any matching meetings" in error
    assert "Would you like to create one instead?" in error


# --- recurrence end-to-end (payload used to be silently dropped) -----------

def test_google_rrule_weekly_with_days_and_count():
    rrule = _rrule_from_recurrence({
        "freq": "weekly", "interval": 2, "days_of_week": ["monday", "wednesday"],
        "end": {"type": "after", "count": 10},
    })
    assert rrule == "RRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE;COUNT=10"


def test_google_rrule_monthly_with_end_date():
    rrule = _rrule_from_recurrence({
        "freq": "monthly", "interval": 1, "day_of_month": 15,
        "end": {"type": "on_date", "date": "2026-12-31"},
    })
    assert rrule == "RRULE:FREQ=MONTHLY;BYMONTHDAY=15;UNTIL=20261231T235959Z"


def test_outlook_recurrence_weekly_with_days_and_count():
    pattern_and_range = _build_recurrence(
        {"freq": "weekly", "interval": 1, "days_of_week": ["monday"], "end": {"type": "after", "count": 5}},
        "2026-07-06T14:00:00",
    )
    assert pattern_and_range["pattern"] == {"type": "weekly", "interval": 1, "daysOfWeek": ["monday"]}
    assert pattern_and_range["range"] == {
        "type": "numbered", "startDate": "2026-07-06", "numberOfOccurrences": 5,
    }
