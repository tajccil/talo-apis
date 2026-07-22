"""Calendar execution-layer regressions: time/duration PATCH persistence,
delete-by-active-context, and no false success on empty updates.

Does not touch conversation routing — only payload compile + connector merge
+ event_resolution active-event shortcut.
"""
from __future__ import annotations

from datetime import datetime
from unittest.mock import MagicMock

import pytest

from app.automation import event_resolution, intent_schemas
from app.integrations.google import calendar_connector as gc
from app.integrations.core.permission_policy import IntegrationError

NOW = datetime(2026, 7, 22, 9, 0)


def _update_schema():
    return intent_schemas.for_intent("update_calendar_event")


# --- Bug 1 / Bug 2: compile emits partial times; connector merges onto live event


def test_update_compile_emits_partial_times_without_date():
    schema = _update_schema()
    payload = schema.compile(
        {"event_id": "e1", "title": "Client Lunch", "startTime": "14:00", "endTime": "15:00"},
        NOW,
    )
    assert payload.get("start") is None  # no date → no full ISO yet
    assert payload["start_time"] == "14:00"
    assert payload["end_time"] == "15:00"


def test_update_compile_emits_duration_minutes_without_start():
    schema = _update_schema()
    payload = schema.compile(
        {"event_id": "e1", "title": "Client Lunch", "duration": 60},
        NOW,
    )
    assert "end" not in payload or payload.get("end") is None
    assert payload["duration_minutes"] == 60


def test_apply_partial_times_merges_onto_live_event():
    live = {"start": {"dateTime": "2026-07-22T11:00:00+05:30"},
            "end": {"dateTime": "2026-07-22T13:00:00+05:30"}}
    out = gc._apply_partial_times(
        {"event_id": "e1", "start_time": "14:00", "end_time": "15:00"}, live,
    )
    assert out["start"].startswith("2026-07-22T14:00")
    assert out["end"].startswith("2026-07-22T15:00")
    assert "start_time" not in out and "end_time" not in out


def test_apply_partial_times_duration_shortens_event():
    live = {"start": {"dateTime": "2026-07-22T14:00:00"},
            "end": {"dateTime": "2026-07-22T16:00:00"}}
    out = gc._apply_partial_times({"event_id": "e1", "duration_minutes": 60}, live)
    assert out["start"].startswith("2026-07-22T14:00")
    assert out["end"].startswith("2026-07-22T15:00")


def test_execute_update_patches_merged_times(monkeypatch):
    live = {
        "id": "e1",
        "summary": "Client Lunch",
        "start": {"dateTime": "2026-07-22T11:00:00"},
        "end": {"dateTime": "2026-07-22T13:00:00"},
        "attendees": [],
    }
    patched = {
        "id": "e1",
        "summary": "Client Lunch",
        "start": {"dateTime": "2026-07-22T14:00:00"},
        "end": {"dateTime": "2026-07-22T15:00:00"},
        "attendees": [],
        "htmlLink": "https://cal/e1",
    }
    bodies = []

    class _Events:
        def get(self, **kw):
            return MagicMock(execute=lambda: dict(live))

        def patch(self, **kw):
            bodies.append(kw.get("body"))
            return MagicMock(execute=lambda: dict(patched))

    class _Svc:
        def events(self):
            return _Events()

    conn = gc.CalendarConnector.__new__(gc.CalendarConnector)
    monkeypatch.setattr(conn, "_service", lambda: _Svc())

    result = conn.execute_update_event({
        "event_id": "e1",
        "calendar_id": "primary",
        "start_time": "14:00",
        "end_time": "15:00",
        "title": "Client Lunch",
    })
    assert bodies and bodies[0].get("start", {}).get("dateTime", "").startswith("2026-07-22T14:00")
    assert bodies[0].get("end", {}).get("dateTime", "").startswith("2026-07-22T15:00")
    assert result["status"] == "updated"
    assert "14:00" in (result["start"] or "")


def test_execute_update_rejects_empty_time_change(monkeypatch):
    """Time requested but live event unreadable → no silent success."""
    class _Events:
        def get(self, **kw):
            raise RuntimeError("boom")

        def patch(self, **kw):
            raise AssertionError("must not patch")

    class _Svc:
        def events(self):
            return _Events()

    conn = gc.CalendarConnector.__new__(gc.CalendarConnector)
    monkeypatch.setattr(conn, "_service", lambda: _Svc())
    with pytest.raises(IntegrationError, match="time change"):
        conn.execute_update_event({
            "event_id": "e1",
            "start_time": "14:00",
            "end_time": "15:00",
        })


# --- Bug 3: delete uses active conversation event when title refers to it


def test_delete_named_lunch_uses_active_event_id():
    ctx = {
        "last_created_event": {
            "id": "evt-lunch",
            "summary": "Client Lunch",
            "calendar_id": "primary",
        },
    }
    outcome = event_resolution.resolve_event(
        user=None,
        action="delete",
        collected={"title": "lunch plan"},
        now=NOW,
        calendar_context=ctx,
        message="delete the lunch plan",
        search_events=lambda u, c, n: (_ for _ in ()).throw(AssertionError("must not search")),
    )
    assert outcome["status"] == event_resolution.RESOLVED
    assert outcome["event"]["event_id"] == "evt-lunch"


def test_delete_unrelated_title_still_searches():
    ctx = {
        "last_created_event": {
            "id": "evt-lunch",
            "summary": "Client Lunch",
            "calendar_id": "primary",
        },
    }
    searched = []

    def fake_search(u, c, n):
        searched.append(c.get("title"))
        return [{"id": "evt-swim", "summary": "Swimming"}]

    outcome = event_resolution.resolve_event(
        user=None,
        action="delete",
        collected={"title": "swimming"},
        now=NOW,
        calendar_context=ctx,
        message="delete swimming",
        search_events=fake_search,
    )
    assert searched == ["swimming"]
    assert outcome["status"] == event_resolution.RESOLVED
    assert outcome["event"]["event_id"] == "evt-swim"


def test_delete_it_still_uses_context():
    ctx = {"last_updated_event": {"id": "evt-1", "summary": "Sync", "calendar_id": "primary"}}
    outcome = event_resolution.resolve_event(
        user=None,
        action="delete",
        collected={"title": "it"},
        now=NOW,
        calendar_context=ctx,
        message="delete it",
        search_events=lambda *a, **k: [],
    )
    assert outcome["event"]["event_id"] == "evt-1"
