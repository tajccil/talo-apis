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
