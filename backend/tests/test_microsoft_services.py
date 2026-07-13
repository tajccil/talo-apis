"""Contacts, To Do, OneNote, and Teams connectors over Microsoft Graph.

Covers, for each new service: registry/scope drift guards, tool read/write
tagging, the not-connected gate, write approval gating, happy-path reads/writes
(with the Graph HTTP layer stubbed), hostile inputs (no 500s), and the adjacent
REST surfaces (/api/connections and /capabilities).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
import requests

from app.automation import tool_registry
from app.integrations.core import crypto, scope_registry
from app.integrations.core.base_connector import READ, WRITE
from app.integrations.core.permission_policy import (
    ConfirmationRequiredError,
    IntegrationError,
    NotConnectedError,
    UpstreamServiceError,
)
from app.integrations.microsoft import graph_client
from app.models import ConnectedAccount

_GRAPH = "https://graph.microsoft.com/"
NEW_SERVICES = ["outlook_contacts", "microsoft_todo", "onenote", "microsoft_teams"]


# --- fixtures ------------------------------------------------------------
@pytest.fixture()
def connect_ms(app):
    """Connect a Microsoft account granting every Microsoft service's scopes."""
    def _connect(user):
        scopes = sorted({
            s for svc in scope_registry.SERVICES.values()
            if svc.provider == "microsoft" for s in svc.scopes
        })
        return ConnectedAccount(
            user_id=str(user.id),
            provider="microsoft",
            provider_account_id="ms-oid-1",
            granted_scopes=scopes,
            connection_status="active",
            encrypted_refresh_token=crypto.encrypt("rt"),
        ).save()

    return _connect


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
def ms_graph(monkeypatch):
    """Stub the Graph HTTP layer: record calls, return `handler(method, url)`."""
    graph_client._breaker.reset()
    monkeypatch.setattr(graph_client.token_manager, "get_access_token", lambda account: "tok")

    stub = SimpleNamespace(handler=lambda m, u: {}, status=200, calls=[])

    def fake_request(method, url, headers=None, params=None, json=None, data=None, timeout=None):
        stub.calls.append(SimpleNamespace(
            method=method, url=url, headers=headers, params=params, json=json, data=data,
        ))
        return _Resp(stub.handler(method, url), status=stub.status)

    monkeypatch.setattr(graph_client.requests, "request", fake_request)
    return stub


def _last(stub):
    return stub.calls[-1]


# --- registry + scope drift guards --------------------------------------
def test_new_services_are_registered_microsoft_oauth():
    for key in NEW_SERVICES:
        svc = scope_registry.get_service(key)
        assert svc is not None, key
        assert svc.provider == "microsoft" and svc.requires_oauth is True


def test_service_scopes_are_stable():
    assert f"{_GRAPH}Contacts.ReadWrite" in scope_registry.scopes_for("outlook_contacts")
    assert f"{_GRAPH}Tasks.ReadWrite" in scope_registry.scopes_for("microsoft_todo")
    assert f"{_GRAPH}Notes.ReadWrite" in scope_registry.scopes_for("onenote")
    teams = scope_registry.scopes_for("microsoft_teams")
    assert {f"{_GRAPH}Chat.Read", f"{_GRAPH}ChatMessage.Send",
            f"{_GRAPH}ChannelMessage.Send"} <= set(teams)


def test_tools_registered_with_correct_modes():
    modes = {s.name: s.mode for s in tool_registry.catalog()}
    expected_read = [
        "outlook_contacts_list_contacts", "outlook_contacts_search_contacts",
        "microsoft_todo_list_task_lists", "microsoft_todo_list_tasks",
        "onenote_list_notebooks", "onenote_list_pages",
        "microsoft_teams_list_chats", "microsoft_teams_list_teams",
    ]
    expected_write = [
        "outlook_contacts_create_contact",
        "microsoft_todo_create_task", "microsoft_todo_complete_task",
        "onenote_create_page",
        "microsoft_teams_send_chat_message", "microsoft_teams_send_channel_message",
    ]
    for name in expected_read:
        assert modes.get(name) == READ, name
    for name in expected_write:
        assert modes.get(name) == WRITE, name
        assert tool_registry.get_spec(name).requires_confirmation is True


# --- not-connected gate --------------------------------------------------
@pytest.mark.parametrize("tool", [
    "outlook_contacts_list_contacts", "microsoft_todo_list_task_lists",
    "onenote_list_notebooks", "microsoft_teams_list_chats",
])
def test_reads_require_a_connection(app, make_user, tool):
    with pytest.raises(NotConnectedError):
        tool_registry.run_read(make_user(), tool, {})


# --- writes require explicit confirmation --------------------------------
@pytest.mark.parametrize("tool,params", [
    ("outlook_contacts_create_contact", {"given_name": "A", "email": "a@b.com"}),
    ("microsoft_todo_create_task", {"title": "x"}),
    ("microsoft_todo_complete_task", {"task_id": "t1"}),
    ("onenote_create_page", {"title": "x"}),
    ("microsoft_teams_send_chat_message", {"chat_id": "19:1", "content": "hi"}),
    ("microsoft_teams_send_channel_message", {"team_id": "t", "channel_id": "c", "content": "hi"}),
])
def test_writes_require_confirmation(app, make_user, connect_ms, tool, params):
    user = make_user()
    connect_ms(user)
    with pytest.raises(ConfirmationRequiredError):
        tool_registry.execute_write(user, tool, params, confirmed=False)


# --- Contacts ------------------------------------------------------------
def test_list_contacts_normalizes(app, make_user, connect_ms, ms_graph):
    user = make_user()
    connect_ms(user)
    ms_graph.handler = lambda m, u: {"value": [
        {"id": "1", "displayName": "Bob Lee", "emailAddresses": [{"address": "bob@x.com"}],
         "mobilePhone": "555"},
    ]}
    result = tool_registry.run_read(user, "outlook_contacts_list_contacts", {})
    assert result["count"] == 1
    assert result["contacts"][0]["emails"] == ["bob@x.com"]
    assert result["contacts"][0]["provider"] == "microsoft"


def test_search_contacts_requires_query(app, make_user, connect_ms, ms_graph):
    user = make_user()
    connect_ms(user)
    with pytest.raises(IntegrationError):
        tool_registry.run_read(user, "outlook_contacts_search_contacts", {"query": "  "})


def test_create_contact_posts_expected_body(app, make_user, connect_ms, ms_graph):
    user = make_user()
    connect_ms(user)
    ms_graph.handler = lambda m, u: {"id": "c1", "displayName": "Al Ice"}
    result = tool_registry.execute_write(
        user, "outlook_contacts_create_contact",
        {"given_name": "Al", "surname": "Ice", "email": "al@ice.com"}, confirmed=True,
    )
    assert result["_audit"]["status"] == "created"
    call = _last(ms_graph)
    assert call.method == "POST" and call.url.endswith("/me/contacts")
    assert call.json["emailAddresses"][0]["address"] == "al@ice.com"


def test_create_contact_rejects_empty(app, make_user, connect_ms, ms_graph):
    user = make_user()
    connect_ms(user)
    with pytest.raises(IntegrationError):
        tool_registry.execute_write(user, "outlook_contacts_create_contact", {}, confirmed=True)


# --- To Do ---------------------------------------------------------------
def test_create_task_resolves_default_list(app, make_user, connect_ms, ms_graph):
    user = make_user()
    connect_ms(user)

    def handler(method, url):
        if url.endswith("/me/todo/lists"):
            return {"value": [
                {"id": "L0", "displayName": "Other"},
                {"id": "LD", "displayName": "Tasks", "wellKnownListName": "defaultList"},
            ]}
        return {"id": "t1", "title": "Buy milk", "status": "notStarted"}

    ms_graph.handler = handler
    result = tool_registry.execute_write(
        user, "microsoft_todo_create_task", {"title": "Buy milk"}, confirmed=True,
    )
    assert result["_audit"]["list_id"] == "LD"  # default list, not the first
    assert _last(ms_graph).url.endswith("/me/todo/lists/LD/tasks")


def test_complete_task_patches_status(app, make_user, connect_ms, ms_graph):
    user = make_user()
    connect_ms(user)
    ms_graph.handler = lambda m, u: {"id": "t1", "title": "x", "status": "completed"}
    result = tool_registry.execute_write(
        user, "microsoft_todo_complete_task", {"task_id": "t1", "list_id": "LD"}, confirmed=True,
    )
    assert result["is_completed"] is True
    call = _last(ms_graph)
    assert call.method == "PATCH" and call.json == {"status": "completed"}


# --- OneNote -------------------------------------------------------------
def test_search_pages_filters_by_title_client_side(app, make_user, connect_ms, ms_graph):
    user = make_user()
    connect_ms(user)
    ms_graph.handler = lambda m, u: {"value": [
        {"id": "1", "title": "Grocery list"},
        {"id": "2", "title": "Meeting notes"},
    ]}
    result = tool_registry.run_read(user, "onenote_search_pages", {"query": "meeting"})
    assert result["count"] == 1 and result["pages"][0]["title"] == "Meeting notes"


def test_create_page_posts_html_body(app, make_user, connect_ms, ms_graph):
    user = make_user()
    connect_ms(user)
    ms_graph.handler = lambda m, u: {"id": "p1", "title": "Notes"}
    result = tool_registry.execute_write(
        user, "onenote_create_page", {"title": "Notes", "content": "hello world"}, confirmed=True,
    )
    assert result["_audit"]["status"] == "created"
    call = _last(ms_graph)
    assert call.headers["Content-Type"] == "application/xhtml+xml"
    assert b"Notes" in call.data and b"hello world" in call.data
    assert call.json is None  # HTML goes via data=, never json=


def test_create_page_escapes_html(app, make_user, connect_ms, ms_graph):
    user = make_user()
    connect_ms(user)
    ms_graph.handler = lambda m, u: {"id": "p1", "title": "x"}
    tool_registry.execute_write(
        user, "onenote_create_page",
        {"title": "<script>", "content": "a & b"}, confirmed=True,
    )
    body = _last(ms_graph).data
    assert b"<script>" not in body and b"&lt;script&gt;" in body
    assert b"a &amp; b" in body


# --- Teams ---------------------------------------------------------------
def test_read_chat_messages_normalizes(app, make_user, connect_ms, ms_graph):
    user = make_user()
    connect_ms(user)
    ms_graph.handler = lambda m, u: {"value": [
        {"id": "m1", "from": {"user": {"displayName": "Sam"}},
         "body": {"content": "hey", "contentType": "text"}},
    ]}
    result = tool_registry.run_read(
        user, "microsoft_teams_read_chat_messages", {"chat_id": "19:abc"},
    )
    assert result["messages"][0]["from"] == "Sam"
    assert result["messages"][0]["content"] == "hey"


def test_send_chat_message_posts_body(app, make_user, connect_ms, ms_graph):
    user = make_user()
    connect_ms(user)
    ms_graph.handler = lambda m, u: {"id": "m9"}
    result = tool_registry.execute_write(
        user, "microsoft_teams_send_chat_message",
        {"chat_id": "19:abc", "content": "ship it"}, confirmed=True,
    )
    assert result["status"] == "sent" and result["message_id"] == "m9"
    call = _last(ms_graph)
    assert call.url.endswith("/chats/19:abc/messages")
    assert call.json["body"]["content"] == "ship it"


def test_send_channel_message_requires_ids(app, make_user, connect_ms, ms_graph):
    user = make_user()
    connect_ms(user)
    with pytest.raises(IntegrationError):
        tool_registry.execute_write(
            user, "microsoft_teams_send_channel_message",
            {"content": "hi"}, confirmed=True,
        )


# --- upstream error translation -----------------------------------------
def test_graph_4xx_becomes_upstream_error(app, make_user, connect_ms, ms_graph):
    user = make_user()
    connect_ms(user)
    ms_graph.status = 404
    with pytest.raises(UpstreamServiceError):
        tool_registry.run_read(user, "outlook_contacts_list_contacts", {})


# --- adjacent REST surfaces ---------------------------------------------
def test_connections_api_lists_new_cards(app, client, make_user, auth_headers):
    user = make_user()
    resp = client.get("/api/connections", headers=auth_headers(user))
    assert resp.status_code == 200
    keys = {c["service"] for c in resp.get_json()["connections"]}
    assert set(NEW_SERVICES) <= keys


def test_capabilities_endpoint_exposes_actions(app, client, make_user, auth_headers):
    user = make_user()
    resp = client.get("/api/connections/microsoft_todo/capabilities", headers=auth_headers(user))
    names = {c["name"] for c in resp.get_json()["capabilities"]}
    assert {"create_task", "complete_task", "list_tasks"} <= names
