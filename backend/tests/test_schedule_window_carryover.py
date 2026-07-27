"""Temporal-context carryover: a resolved day/window sticks across schedule
domains until the user names a new one.

Bug: "tomorrow's tasks" then "what do I have on meetings" answered *today*.
Fix: persist ``lastWindow`` and apply it on bare schedule/meeting reads.
"""
from __future__ import annotations

from datetime import datetime

from app.automation import calendar_flow, collect_service
from app.integrations.core import scope_registry
from app.integrations.google.calendar_connector import CalendarConnector

NOW = datetime(2026, 7, 21, 15, 0)  # Tuesday afternoon — "today is over" vibe
TOMORROW = "2026-07-22"
TODAY = "2026-07-21"


def _connect(connect_account, user, *services):
    scopes = []
    for s in services:
        scopes.extend(scope_registry.scopes_for(s))
    connect_account(user, scopes)


def _events(monkeypatch, events):
    monkeypatch.setattr(
        CalendarConnector, "execute_read_action",
        lambda self, action, params=None: {"events": events, "count": len(events)},
    )


def _window(state) -> dict:
    return ((state or {}).get("calendar_context") or {}).get("lastWindow") or {}


def _collected(result) -> dict:
    return result.get("collected") or (result.get("state") or {}).get("collected") or {}


# ----------------------------------------------------------------------
# Unit: shared helpers
# ----------------------------------------------------------------------

def test_resolve_schedule_date_message_beats_last_window():
    ctx = {"lastWindow": {"startDate": TOMORROW, "range": "day"}}
    assert calendar_flow.resolve_schedule_date("today's meetings", NOW, ctx) == TODAY
    assert calendar_flow.resolve_schedule_date("any meetings", NOW, ctx) == TOMORROW
    assert calendar_flow.resolve_schedule_date("any meetings", NOW, {}) == TODAY


def test_apply_schedule_window_remembers_and_overrides():
    ctx: dict = {}
    out = calendar_flow.apply_schedule_window(
        "let's check tomorrow's tasks", {}, ctx, NOW,
    )
    assert out["startDate"] == TOMORROW
    assert ctx["lastWindow"]["startDate"] == TOMORROW

    out2 = calendar_flow.apply_schedule_window("today's meetings", {}, ctx, NOW)
    assert out2["startDate"] == TODAY
    assert ctx["lastWindow"]["startDate"] == TODAY


# ----------------------------------------------------------------------
# End-to-end through collect()
# ----------------------------------------------------------------------

def test_tomorrow_tasks_then_bare_meetings_uses_tomorrow(
    app, make_user, connect_account, monkeypatch,
):
    """1. tomorrow tasks → bare meetings ask → tomorrow."""
    user = make_user()
    _connect(connect_account, user, "calendar", "tasks")
    _events(monkeypatch, [{
        "id": "e1", "summary": "Sync",
        "start": {"dateTime": f"{TOMORROW}T10:00:00+05:30"},
        "end": {"dateTime": f"{TOMORROW}T10:30:00+05:30"},
        "attendees": [],
    }])

    t1 = collect_service.collect(
        user, app.config, "let's check tomorrow's tasks", state={}, now=NOW,
    )
    assert t1.get("intent") == "list_tasks"
    assert _collected(t1).get("startDate") == TOMORROW
    assert _window(t1.get("state")).get("startDate") == TOMORROW

    t2 = collect_service.collect(
        user, app.config, "what do I have on meetings", state=t1["state"], now=NOW,
    )
    assert t2.get("reply") == "calendar_read"
    assert "Today you have" not in (t2.get("message") or "")
    assert "don't have any meetings scheduled for today" not in (t2.get("message") or "").lower()
    assert _window(t2.get("state")).get("startDate") == TOMORROW
    # Spoken day label for 2026-07-22 is Wednesday.
    assert "Wednesday" in (t2.get("message") or "")


def test_tomorrow_tasks_then_todays_meetings_overrides(
    app, make_user, connect_account, monkeypatch,
):
    """2. tomorrow tasks → "today's meetings" → today."""
    user = make_user()
    _connect(connect_account, user, "calendar")
    _events(monkeypatch, [])

    state = {
        "calendar_context": {"lastWindow": {"startDate": TOMORROW, "range": "day"}},
    }
    t2 = collect_service.collect(
        user, app.config, "today's meetings", state=state, now=NOW,
    )
    assert t2.get("reply") == "calendar_read"
    assert "today" in (t2.get("message") or "").lower()
    assert _window(t2.get("state")).get("startDate") == TODAY


def test_bare_meetings_without_prior_window_defaults_to_today(
    app, make_user, connect_account, monkeypatch,
):
    """3. No prior day context → meetings default to today (unchanged)."""
    user = make_user()
    _connect(connect_account, user, "calendar")
    _events(monkeypatch, [])

    r = collect_service.collect(
        user, app.config, "what do I have on meetings", state={}, now=NOW,
    )
    assert r.get("reply") == "calendar_read"
    assert "today" in (r.get("message") or "").lower()
    # Documented default: bare meetings with no lastWindow → today.
    assert calendar_flow.resolve_schedule_date("any meetings", NOW, None) == TODAY


def test_tomorrow_calendar_then_tasks_reuses_window(app, make_user, connect_account):
    """4. tomorrow calendar → "what about tasks" → tomorrow on collected/state."""
    user = make_user()
    _connect(connect_account, user, "calendar", "tasks")

    t1 = collect_service.collect(
        user, app.config, "what's on my calendar tomorrow", state={}, now=NOW,
    )
    assert t1.get("intent") == "list_events"
    assert _collected(t1).get("startDate") == TOMORROW
    assert _window(t1.get("state")).get("startDate") == TOMORROW

    t2 = collect_service.collect(
        user, app.config, "what about tasks", state=t1["state"], now=NOW,
    )
    assert t2.get("intent") == "list_tasks"
    assert _collected(t2).get("startDate") == TOMORROW
    assert _window(t2.get("state")).get("startDate") == TOMORROW


def test_list_events_payload_reuses_last_window(app, make_user):
    """Non-inline list path ("what's on my calendar") also reuses lastWindow."""
    user = make_user()
    state = {
        "calendar_context": {"lastWindow": {"startDate": TOMORROW, "range": "day"}},
    }
    r = collect_service.collect(
        user, app.config, "what's on my calendar", state=state, now=NOW,
    )
    assert r.get("intent") == "list_events"
    payload = r.get("payload") or {}
    assert (payload.get("time_min") or "")[:10] == TOMORROW
