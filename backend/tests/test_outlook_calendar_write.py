"""Outlook Calendar writes: create / create-with-Teams / update / cancel.

Outlook Calendar used to be read-only; it now mirrors Google Calendar's write
surface over Microsoft Graph. The behaviour that matters: writes require the
Calendars.ReadWrite scope (a read-only grant must prompt a reconnect, not 500),
every write needs explicit approval, a "meeting" adds a Teams join link, and
hostile inputs raise a friendly error rather than crashing.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
import requests

from app.automation import tool_registry
from app.integrations.core import crypto
from app.integrations.core.base_connector import READ, WRITE
from app.integrations.core.permission_policy import (
    ConfirmationRequiredError,
    IntegrationError,
    MissingScopeError,
)
from app.integrations.microsoft import graph_client
from app.models import ConnectedAccount

CAL_RW = "https://graph.microsoft.com/Calendars.ReadWrite"
CAL_READ = "https://graph.microsoft.com/Calendars.Read"

_EVENT = {"title": "Sync", "start": "2026-07-12T16:00:00",
          "end": "2026-07-12T17:00:00", "timezone": "Asia/Kolkata",
          "attendees": ["a@b.com"]}


class _Resp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
        self.content = b"{}" if payload is not None else b""

    def json(self):
        return self._payload or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            err = requests.exceptions.HTTPError(f"{self.status_code}")
            err.response = self
            raise err


@pytest.fixture()
def connect_outlook_cal(app):
    def _connect(user, scopes=(CAL_RW, "offline_access")):
        return ConnectedAccount(
            user_id=str(user.id), provider="microsoft", provider_account_id="ms-oid-1",
            granted_scopes=list(scopes), connection_status="active",
            encrypted_refresh_token=crypto.encrypt("rt"),
        ).save()

    return _connect


@pytest.fixture()
def ms_graph(monkeypatch):
    graph_client._breaker.reset()
    monkeypatch.setattr(graph_client.token_manager, "get_access_token", lambda account: "tok")
    stub = SimpleNamespace(handler=lambda m, u: {}, status=200, calls=[])

    def fake_request(method, url, headers=None, params=None, json=None, data=None, timeout=None):
        stub.calls.append(SimpleNamespace(method=method, url=url, json=json, params=params))
        return _Resp(stub.handler(method, url), status=stub.status)

    monkeypatch.setattr(graph_client.requests, "request", fake_request)
    return stub


def _last(stub):
    return stub.calls[-1]


# --- registration --------------------------------------------------------
def test_write_tools_are_registered_and_need_confirmation():
    modes = {s.name: s for s in tool_registry.catalog()}
    for name in ("outlook_calendar_create_event", "outlook_calendar_create_meeting",
                 "outlook_calendar_update_event", "outlook_calendar_cancel_event"):
        assert modes[name].mode == WRITE, name
        assert modes[name].requires_confirmation is True
    assert modes["outlook_calendar_list_events"].mode == READ


# --- create --------------------------------------------------------------
def test_create_event_posts_a_graph_body(app, make_user, connect_outlook_cal, ms_graph):
    user = make_user()
    connect_outlook_cal(user)
    ms_graph.handler = lambda m, u: {"id": "evt1", "subject": "Sync",
                                     "webLink": "https://outlook.example/evt1"}

    result = tool_registry.execute_write(user, "outlook_calendar_create_event", _EVENT, confirmed=True)

    call = _last(ms_graph)
    assert call.method == "POST" and call.url.endswith("/me/events")
    body = call.json
    assert body["subject"] == "Sync"
    assert body["start"] == {"dateTime": "2026-07-12T16:00:00", "timeZone": "Asia/Kolkata"}
    assert body["attendees"][0]["emailAddress"]["address"] == "a@b.com"
    assert "isOnlineMeeting" not in body
    assert result["status"] == "created" and result["event_id"] == "evt1"


def test_create_meeting_adds_a_teams_link(app, make_user, connect_outlook_cal, ms_graph):
    user = make_user()
    connect_outlook_cal(user)
    join = "https://teams.microsoft.com/l/meetup-join/xyz"
    ms_graph.handler = lambda m, u: {"id": "evt2", "subject": "Sync",
                                     "onlineMeeting": {"joinUrl": join}}

    result = tool_registry.execute_write(user, "outlook_calendar_create_meeting", _EVENT, confirmed=True)

    body = _last(ms_graph).json
    assert body["isOnlineMeeting"] is True
    assert body["onlineMeetingProvider"] == "teamsForBusiness"
    assert result["teams_join_url"] == join


# --- update / cancel -----------------------------------------------------
def test_update_event_patches_by_id(app, make_user, connect_outlook_cal, ms_graph):
    user = make_user()
    connect_outlook_cal(user)
    ms_graph.handler = lambda m, u: {"id": "evt9", "subject": "Renamed"}

    result = tool_registry.execute_write(
        user, "outlook_calendar_update_event",
        {"event_id": "evt9", "title": "Renamed"}, confirmed=True,
    )
    call = _last(ms_graph)
    assert call.method == "PATCH" and call.url.endswith("/me/events/evt9")
    assert call.json["subject"] == "Renamed"
    assert result["status"] == "updated"


def test_update_add_attendee_merges_with_existing_roster(app, make_user, connect_outlook_cal, ms_graph):
    """Adding an attendee to an event must UNION with its current guests — a PATCH
    that shipped only the new address would drop everyone already invited."""
    user = make_user()
    connect_outlook_cal(user)

    def handler(method, url):
        if method == "GET":  # the pre-merge read of the current roster
            return {"attendees": [{"emailAddress": {"address": "old@x.com"}, "type": "required",
                                   "status": {"response": "accepted"}}]}
        return {"id": "evt9", "subject": "Sync",
                "attendees": [{"emailAddress": {"address": "old@x.com"}},
                              {"emailAddress": {"address": "new@x.com"}}]}

    ms_graph.handler = handler
    result = tool_registry.execute_write(
        user, "outlook_calendar_update_event",
        {"event_id": "evt9", "attendees": ["new@x.com"], "attendees_mode": "add"}, confirmed=True,
    )
    patched = _last(ms_graph).json
    addrs = {a["emailAddress"]["address"] for a in patched["attendees"]}
    assert addrs == {"old@x.com", "new@x.com"}
    assert set(result["attendees"]) == {"old@x.com", "new@x.com"}


def test_update_add_attendee_never_drops_roster_on_read_failure(app, make_user, connect_outlook_cal, ms_graph):
    def handler(method, url):
        if method == "GET":
            raise RuntimeError("graph down")
        return {"id": "evt9", "subject": "Sync"}

    user = make_user()
    connect_outlook_cal(user)
    ms_graph.handler = handler
    tool_registry.execute_write(
        user, "outlook_calendar_update_event",
        {"event_id": "evt9", "title": "Sync", "attendees": ["new@x.com"], "attendees_mode": "add"},
        confirmed=True,
    )
    # Read failed → the attendee change is dropped, not replace-shipped.
    assert "attendees" not in _last(ms_graph).json


def test_cancel_event_deletes_by_id(app, make_user, connect_outlook_cal, ms_graph):
    user = make_user()
    connect_outlook_cal(user)
    result = tool_registry.execute_write(
        user, "outlook_calendar_cancel_event", {"event_id": "evt9"}, confirmed=True,
    )
    call = _last(ms_graph)
    assert call.method == "DELETE" and call.url.endswith("/me/events/evt9")
    assert result["status"] == "cancelled"


# --- gates ---------------------------------------------------------------
def test_writes_require_confirmation(app, make_user, connect_outlook_cal):
    user = make_user()
    connect_outlook_cal(user)
    with pytest.raises(ConfirmationRequiredError):
        tool_registry.execute_write(user, "outlook_calendar_create_event", _EVENT, confirmed=False)


def test_read_only_grant_prompts_reconnect_for_writes(app, make_user, connect_outlook_cal):
    """A Calendars.Read-only connection can't write -- it must ask to reconnect."""
    user = make_user()
    connect_outlook_cal(user, scopes=(CAL_READ, "offline_access"))
    with pytest.raises(MissingScopeError):
        tool_registry.execute_write(user, "outlook_calendar_create_event", _EVENT, confirmed=True)


# --- hostile inputs: no 500s ---------------------------------------------
@pytest.mark.parametrize("tool,params", [
    ("outlook_calendar_create_event", {"title": "No times"}),
    ("outlook_calendar_create_meeting", {}),
    ("outlook_calendar_update_event", {"title": "no id"}),
    ("outlook_calendar_cancel_event", {}),
])
def test_hostile_inputs_raise_friendly_errors(app, make_user, connect_outlook_cal, ms_graph, tool, params):
    user = make_user()
    connect_outlook_cal(user)
    with pytest.raises(IntegrationError):
        tool_registry.execute_write(user, tool, params, confirmed=True)


# --- recurrence ------------------------------------------------------------

def _recurring_event(**recurrence):
    return {**_EVENT, "recurrence": {"freq": "daily", "interval": 1, "end": {"type": "never"}, **recurrence}}


def test_create_daily_recurrence_posts_pattern(app, make_user, connect_outlook_cal, ms_graph):
    user = make_user()
    connect_outlook_cal(user)
    ms_graph.handler = lambda m, u: {"id": "evt1"}

    tool_registry.execute_write(user, "outlook_calendar_create_event", _recurring_event(), confirmed=True)

    body = _last(ms_graph).json
    assert body["recurrence"]["pattern"] == {"type": "daily", "interval": 1}
    assert body["recurrence"]["range"]["type"] == "noEnd"


def test_create_weekly_recurrence_with_days_of_week(app, make_user, connect_outlook_cal, ms_graph):
    user = make_user()
    connect_outlook_cal(user)
    ms_graph.handler = lambda m, u: {"id": "evt1"}
    event = _recurring_event(freq="weekly", days_of_week=["monday", "wednesday"])

    tool_registry.execute_write(user, "outlook_calendar_create_event", event, confirmed=True)

    pattern = _last(ms_graph).json["recurrence"]["pattern"]
    assert pattern["type"] == "weekly"
    assert pattern["daysOfWeek"] == ["monday", "wednesday"]


def test_create_monthly_recurrence_uses_day_of_month(app, make_user, connect_outlook_cal, ms_graph):
    user = make_user()
    connect_outlook_cal(user)
    ms_graph.handler = lambda m, u: {"id": "evt1"}
    event = _recurring_event(freq="monthly", day_of_month=12)

    tool_registry.execute_write(user, "outlook_calendar_create_event", event, confirmed=True)

    pattern = _last(ms_graph).json["recurrence"]["pattern"]
    assert pattern["type"] == "absoluteMonthly"
    assert pattern["dayOfMonth"] == 12


def test_create_yearly_recurrence_includes_month(app, make_user, connect_outlook_cal, ms_graph):
    user = make_user()
    connect_outlook_cal(user)
    ms_graph.handler = lambda m, u: {"id": "evt1"}
    event = _recurring_event(freq="yearly", day_of_month=12)

    tool_registry.execute_write(user, "outlook_calendar_create_event", event, confirmed=True)

    pattern = _last(ms_graph).json["recurrence"]["pattern"]
    assert pattern["type"] == "absoluteYearly"
    assert pattern["month"] == 7  # from _EVENT's start "2026-07-12T..."


def test_create_custom_interval_every_two_weeks(app, make_user, connect_outlook_cal, ms_graph):
    user = make_user()
    connect_outlook_cal(user)
    ms_graph.handler = lambda m, u: {"id": "evt1"}
    event = _recurring_event(freq="weekly", interval=2, days_of_week=["monday"])

    tool_registry.execute_write(user, "outlook_calendar_create_event", event, confirmed=True)

    assert _last(ms_graph).json["recurrence"]["pattern"]["interval"] == 2


def test_create_recurrence_end_after_n_occurrences(app, make_user, connect_outlook_cal, ms_graph):
    user = make_user()
    connect_outlook_cal(user)
    ms_graph.handler = lambda m, u: {"id": "evt1"}
    event = _recurring_event(end={"type": "after", "count": 10})

    tool_registry.execute_write(user, "outlook_calendar_create_event", event, confirmed=True)

    rng = _last(ms_graph).json["recurrence"]["range"]
    assert rng == {"type": "numbered", "startDate": "2026-07-12", "numberOfOccurrences": 10}


def test_create_recurrence_end_on_date(app, make_user, connect_outlook_cal, ms_graph):
    user = make_user()
    connect_outlook_cal(user)
    ms_graph.handler = lambda m, u: {"id": "evt1"}
    event = _recurring_event(end={"type": "on_date", "date": "2026-12-31"})

    tool_registry.execute_write(user, "outlook_calendar_create_event", event, confirmed=True)

    rng = _last(ms_graph).json["recurrence"]["range"]
    assert rng == {"type": "endDate", "startDate": "2026-07-12", "endDate": "2026-12-31"}


def test_create_recurrence_no_end_defaults_to_no_end(app, make_user, connect_outlook_cal, ms_graph):
    user = make_user()
    connect_outlook_cal(user)
    ms_graph.handler = lambda m, u: {"id": "evt1"}

    tool_registry.execute_write(user, "outlook_calendar_create_event", _recurring_event(), confirmed=True)

    rng = _last(ms_graph).json["recurrence"]["range"]
    assert rng == {"type": "noEnd", "startDate": "2026-07-12"}


def test_invalid_recurrence_freq_raises_integration_error(app, make_user, connect_outlook_cal, ms_graph):
    user = make_user()
    connect_outlook_cal(user)
    event = _recurring_event(freq="fortnightly")
    with pytest.raises(IntegrationError):
        tool_registry.execute_write(user, "outlook_calendar_create_event", event, confirmed=True)


def test_update_event_series_uses_same_recurrence_body_shape(app, make_user, connect_outlook_cal, ms_graph):
    """Update/delete act on the whole series via the master event id -- no
    special occurrence-targeting code is needed; the same body-builder applies."""
    user = make_user()
    connect_outlook_cal(user)
    ms_graph.handler = lambda m, u: {"id": "evt9"}
    event = {"event_id": "evt9", **_recurring_event(freq="weekly", days_of_week=["friday"])}

    tool_registry.execute_write(user, "outlook_calendar_update_event", event, confirmed=True)

    call = _last(ms_graph)
    assert call.method == "PATCH" and call.url.endswith("/me/events/evt9")
    assert call.json["recurrence"]["pattern"]["daysOfWeek"] == ["friday"]


# --- reminders ---------------------------------------------------------

def test_create_event_sets_reminder_minutes(app, make_user, connect_outlook_cal, ms_graph):
    user = make_user()
    connect_outlook_cal(user)
    ms_graph.handler = lambda m, u: {"id": "evt1"}
    event = {**_EVENT, "reminder_minutes": 30}

    tool_registry.execute_write(user, "outlook_calendar_create_event", event, confirmed=True)

    body = _last(ms_graph).json
    assert body["isReminderOn"] is True
    assert body["reminderMinutesBeforeStart"] == 30


def test_create_event_no_reminder_key_omits_reminder_fields(app, make_user, connect_outlook_cal, ms_graph):
    user = make_user()
    connect_outlook_cal(user)
    ms_graph.handler = lambda m, u: {"id": "evt1"}

    tool_registry.execute_write(user, "outlook_calendar_create_event", _EVENT, confirmed=True)

    body = _last(ms_graph).json
    assert "isReminderOn" not in body
    assert "reminderMinutesBeforeStart" not in body


def test_update_event_removes_reminder_with_zero(app, make_user, connect_outlook_cal, ms_graph):
    user = make_user()
    connect_outlook_cal(user)
    ms_graph.handler = lambda m, u: {"id": "evt9"}
    event = {"event_id": "evt9", "title": "Sync", "reminder_minutes": 0}

    tool_registry.execute_write(user, "outlook_calendar_update_event", event, confirmed=True)

    body = _last(ms_graph).json
    assert body["isReminderOn"] is False
    assert "reminderMinutesBeforeStart" not in body


# --- timezone (per-event / DST) ------------------------------------------

def test_create_event_uses_per_event_timezone(app, make_user, connect_outlook_cal, ms_graph):
    user = make_user()
    connect_outlook_cal(user)
    ms_graph.handler = lambda m, u: {"id": "evt1"}
    event = {**_EVENT, "timezone": "America/New_York"}

    tool_registry.execute_write(user, "outlook_calendar_create_event", event, confirmed=True)

    body = _last(ms_graph).json
    assert body["start"]["timeZone"] == "America/New_York"
    assert body["end"]["timeZone"] == "America/New_York"


@pytest.mark.parametrize("start,end", [
    ("2026-03-08T02:30:00", "2026-03-08T03:30:00"),  # US spring-forward: nonexistent local time
    ("2026-11-01T01:30:00", "2026-11-01T02:30:00"),  # US fall-back: ambiguous local time
])
def test_create_event_dst_transition_times_pass_through_verbatim(
    app, make_user, connect_outlook_cal, ms_graph, start, end,
):
    """Graph resolves DST for the given IANA zone; this backend must never
    attempt its own DST arithmetic on the naive ISO strings it stores."""
    user = make_user()
    connect_outlook_cal(user)
    ms_graph.handler = lambda m, u: {"id": "evt1"}
    event = {"title": "Sync", "start": start, "end": end, "timezone": "America/New_York"}

    tool_registry.execute_write(user, "outlook_calendar_create_event", event, confirmed=True)

    body = _last(ms_graph).json
    assert body["start"] == {"dateTime": start, "timeZone": "America/New_York"}
    assert body["end"] == {"dateTime": end, "timeZone": "America/New_York"}


# --- conflict detection ----------------------------------------------------

def _schedule_handler(items):
    def handler(method, url):
        if url.endswith("/me/calendar/getSchedule"):
            return {"value": [{"scheduleId": "me@x.com", "scheduleItems": items}]}
        if url.endswith("/me") or "/me?" in url:
            return {"mail": "me@x.com"}
        return {"id": "evt1"}
    return handler


def test_preview_create_event_flags_overlapping_busy_block(app, make_user, connect_outlook_cal, ms_graph):
    user = make_user()
    connect_outlook_cal(user)
    ms_graph.handler = _schedule_handler([
        {"status": "busy",
         "start": {"dateTime": "2026-07-12T16:30:00"}, "end": {"dateTime": "2026-07-12T17:00:00"}},
    ])

    result = tool_registry.prepare_write(user, "outlook_calendar_create_event", _EVENT)

    assert len(result["preview"]["conflicts"]) == 1


def test_preview_create_event_no_conflicts_is_clean(app, make_user, connect_outlook_cal, ms_graph):
    user = make_user()
    connect_outlook_cal(user)
    ms_graph.handler = _schedule_handler([])

    result = tool_registry.prepare_write(user, "outlook_calendar_create_event", _EVENT)

    assert result["preview"]["conflicts"] == []


def test_preview_update_event_skips_conflict_check_when_time_unchanged(
    app, make_user, connect_outlook_cal, ms_graph,
):
    user = make_user()
    connect_outlook_cal(user)
    ms_graph.handler = _schedule_handler([
        {"status": "busy",
         "start": {"dateTime": "2026-07-12T16:30:00"}, "end": {"dateTime": "2026-07-12T17:00:00"}},
    ])

    result = tool_registry.prepare_write(
        user, "outlook_calendar_update_event", {"event_id": "evt9", "title": "Renamed"},
    )

    assert result["preview"]["conflicts"] == []
    assert not any(c.url.endswith("/me/calendar/getSchedule") for c in ms_graph.calls)


def test_conflict_check_failure_does_not_block_preview(app, make_user, connect_outlook_cal, ms_graph):
    user = make_user()
    connect_outlook_cal(user)
    ms_graph.status = 500
    ms_graph.handler = lambda m, u: {}

    result = tool_registry.prepare_write(user, "outlook_calendar_create_event", _EVENT)

    assert result["preview"]["conflicts"] == []
