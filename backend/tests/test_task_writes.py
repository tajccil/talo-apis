"""Task complete / update / delete across both providers.

Google Tasks already had full CRUD; Microsoft To Do gained update + delete here.
This covers: the new Microsoft Graph writes, provider-aware routing of the three
task-write intents, and the title -> task_id resolution (a user names the task,
not its id) that feeds the connected provider.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
import requests

from app.automation import collect_service, intent_router, tool_registry
from app.integrations.core import crypto, scope_registry
from app.integrations.core.base_connector import WRITE
from app.integrations.core.permission_policy import ConfirmationRequiredError, IntegrationError
from app.integrations.microsoft import graph_client
from app.models import ConnectedAccount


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
    graph_client._breaker.reset()
    monkeypatch.setattr(graph_client.token_manager, "get_access_token", lambda a: "tok")
    stub = SimpleNamespace(status=200, calls=[])

    def handler(method, url):
        if url.endswith("/me/todo/lists"):
            return {"value": [{"id": "L1", "wellKnownListName": "defaultList"}]}
        return {"id": "T1", "title": "Renamed", "status": "notStarted"}

    def fake_request(method, url, headers=None, params=None, json=None, data=None, timeout=None):
        stub.calls.append(SimpleNamespace(method=method, url=url, json=json))
        return _Resp(handler(method, url), status=stub.status)

    monkeypatch.setattr(graph_client.requests, "request", fake_request)
    return stub


def _connect(user, provider, service_key, account_id):
    return ConnectedAccount(
        user_id=str(user.id), provider=provider, provider_account_id=account_id,
        granted_scopes=list(scope_registry.scopes_for(service_key)), connection_status="active",
        encrypted_refresh_token=crypto.encrypt("rt"),
    ).save()


# --- Microsoft To Do gained update + delete --------------------------------
def test_todo_update_delete_are_registered_writes():
    modes = {s.name: s for s in tool_registry.catalog()}
    for name in ("microsoft_todo_update_task", "microsoft_todo_delete_task"):
        assert modes[name].mode == WRITE
        assert modes[name].requires_confirmation is True


def test_todo_update_patches_title_and_notes(app, make_user, ms_graph):
    user = make_user()
    _connect(user, "microsoft", "microsoft_todo", "m1")
    tool_registry.execute_write(
        user, "microsoft_todo_update_task",
        {"task_id": "T1", "title": "New name", "notes": "buy the oat one"}, confirmed=True,
    )
    patch = [c for c in ms_graph.calls if c.method == "PATCH"][-1]
    assert patch.url.endswith("/me/todo/lists/L1/tasks/T1")
    assert patch.json["title"] == "New name"
    assert patch.json["body"] == {"content": "buy the oat one", "contentType": "text"}


def test_todo_delete_deletes(app, make_user, ms_graph):
    user = make_user()
    _connect(user, "microsoft", "microsoft_todo", "m1")
    result = tool_registry.execute_write(
        user, "microsoft_todo_delete_task", {"task_id": "T1"}, confirmed=True,
    )
    dele = [c for c in ms_graph.calls if c.method == "DELETE"][-1]
    assert dele.url.endswith("/me/todo/lists/L1/tasks/T1")
    assert result["status"] == "deleted"


def test_todo_writes_need_confirmation_and_a_task_id(app, make_user, ms_graph):
    user = make_user()
    _connect(user, "microsoft", "microsoft_todo", "m1")
    with pytest.raises(ConfirmationRequiredError):
        tool_registry.execute_write(user, "microsoft_todo_delete_task", {"task_id": "T1"})
    with pytest.raises(IntegrationError):
        tool_registry.execute_write(user, "microsoft_todo_update_task", {"task_id": "T1"}, confirmed=True)


# --- provider-aware routing of the task-write intents ----------------------
@pytest.mark.parametrize("g_tool,m_tool", [
    ("tasks_complete_task", "microsoft_todo_complete_task"),
    ("tasks_update_task", "microsoft_todo_update_task"),
    ("tasks_delete_task", "microsoft_todo_delete_task"),
])
def test_task_writes_route_to_connected_provider(app, make_user, g_tool, m_tool):
    ms_user = make_user("ms@x.com")
    _connect(ms_user, "microsoft", "microsoft_todo", "m1")
    assert collect_service._route_by_connection(ms_user, g_tool, "") == (m_tool, False, "microsoft")

    g_user = make_user("g@x.com")
    _connect(g_user, "google", "tasks", g_user.google_subject_id)
    assert collect_service._route_by_connection(g_user, g_tool, "") == (g_tool, False, "google")


# --- title -> id resolution ------------------------------------------------
def _fake_conn(tasks):
    return SimpleNamespace(execute_read_action=lambda action, params: {"tasks": tasks})


def test_resolve_task_by_title_matches(app, make_user, monkeypatch):
    from app.integrations.google import registry as g_reg
    monkeypatch.setattr(g_reg, "get_connector",
                        lambda svc, user: _fake_conn([{"id": "a", "title": "Buy milk"},
                                                      {"id": "b", "title": "Call bank"}]))
    tid, err = collect_service._resolve_task_by_title(make_user(), "google", "buy milk")
    assert tid == "a" and err is None


def test_resolve_task_by_title_not_found_lists_options(app, make_user, monkeypatch):
    from app.integrations.microsoft import registry as m_reg
    monkeypatch.setattr(m_reg, "get_connector",
                        lambda svc, user: _fake_conn([{"id": "a", "title": "Buy milk"}]))
    tid, err = collect_service._resolve_task_by_title(make_user(), "microsoft", "pay rent")
    assert tid is None and "Buy milk" in err


def test_resolve_payload_promotes_new_title_for_update(app, make_user, monkeypatch):
    monkeypatch.setattr(collect_service, "_resolve_task_by_title", lambda u, p, t: ("T9", None))
    payload, err = collect_service._resolve_task_payload(
        make_user(), "tasks_update_task",
        {"title": "old", "newTitle": "new"}, {"title": "old", "newTitle": "new"},
    )
    assert err is None and payload["task_id"] == "T9" and payload["title"] == "new"
    assert "newTitle" not in payload


def test_resolve_payload_drops_lookup_title_for_complete(app, make_user, monkeypatch):
    monkeypatch.setattr(collect_service, "_resolve_task_by_title", lambda u, p, t: ("T9", None))
    payload, err = collect_service._resolve_task_payload(
        make_user(), "tasks_complete_task", {"title": "old"}, {"title": "old"},
    )
    assert err is None and payload["task_id"] == "T9" and "title" not in payload


# --- end-to-end through collect() ------------------------------------------
@pytest.mark.parametrize("message,tool", [
    ("complete task buy milk", "microsoft_todo_complete_task"),
    ("delete the buy milk task", "microsoft_todo_delete_task"),
    ("rename buy milk task to buy oat milk", "microsoft_todo_update_task"),
])
def test_collect_resolves_and_routes_task_writes(app, make_user, monkeypatch, message, tool):
    user = make_user()
    _connect(user, "microsoft", "microsoft_todo", "m1")
    monkeypatch.setattr(collect_service, "_resolve_task_by_title",
                        lambda u, provider, title: ("TID", None))
    # A connected write is now executed by the backend — capture the params it
    # runs with (proving the tool + resolved task_id are correct) via a spy.
    captured = {}

    def fake_run(u, t, params, confirmed=False):
        captured["tool"] = t
        captured["params"] = params
        return {"mode": "write", "tool": t, "executed": True, "result": {"status": "ok"}}

    monkeypatch.setattr(collect_service.execution_policy, "run", fake_run)

    result = collect_service.collect(user, app.config, message, state={})
    assert result["tool"] == tool
    assert result["complete"] is True
    assert result["executed"] is True
    assert captured["tool"] == tool
    assert captured["params"]["task_id"] == "TID"
