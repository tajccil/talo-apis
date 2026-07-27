"""Bulk 'mark everything/all as done' after an incomplete-task count/list.

Regression: follow-up must HITL-confirm complete of the active incomplete set,
never re-run list_tasks and dump the same inventory.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.automation import collect_service, intent_router
from app.integrations.core import crypto, scope_registry
from app.models import ConnectedAccount


def _connect_tasks(user):
    return ConnectedAccount(
        user_id=str(user.id), provider="google",
        provider_account_id=user.google_subject_id or "g1",
        granted_scopes=list(scope_registry.scopes_for("tasks")),
        connection_status="active",
        encrypted_refresh_token=crypto.encrypt("rt"),
    ).save()


def _fake_conn(tasks):
    return SimpleNamespace(execute_read_action=lambda action, params: {"tasks": tasks})


@pytest.mark.parametrize("msg", [
    "can you please mark everything as done",
    "mark everything as done",
    "mark all as done",
    "complete all",
    "mark all tasks as done",
    "complete all tasks",
])
def test_bulk_complete_phrases_route_to_complete_not_list(msg):
    assert intent_router.is_bulk_task_complete(msg) is True
    r = intent_router.route(msg)
    assert r["suggestions"][0]["tool"] == "tasks_complete_task"
    assert r["suggestions"][0]["params"].get("complete_all") is True
    assert "title" not in r["suggestions"][0]["params"]


def test_how_many_not_done_routes_to_list_not_complete():
    msg = "how many tasks I have which are not done"
    r = intent_router.route(msg)
    assert r["suggestions"][0]["tool"] == "tasks_list_tasks"


def test_mark_everything_without_task_context_clarifies(app, make_user, monkeypatch):
    user = make_user()
    _connect_tasks(user)
    monkeypatch.setattr(
        "app.integrations.google.registry.get_connector",
        lambda svc, u: _fake_conn([{"id": "a", "title": "Buy milk"}, {"id": "b", "title": "Call"}]),
    )
    # No LLM override — deterministic path only.
    monkeypatch.setattr(collect_service.llm_extractor, "is_enabled", lambda cfg: False)

    result = collect_service.collect(user, app.config, "mark everything as done", state={})
    assert result.get("tool") in (None, "tasks_complete_task") or result.get("matched") is not False
    # Must ask / clarify — never a completed list dump of the same tasks.
    text = (result.get("message") or result.get("ask") or "").lower()
    assert "which task" in text or "incomplete" in text or "specific" in text
    assert result.get("requires_confirmation") is not True
    assert "you have 2 tasks" not in text


def test_mark_all_done_with_prior_incomplete_set_confirms(app, make_user, monkeypatch):
    user = make_user()
    _connect_tasks(user)
    tasks = [
        {"id": "a", "title": "Buy milk", "status": "needsAction"},
        {"id": "b", "title": "Call bank", "status": "needsAction"},
        {"id": "c", "title": "Ship it", "status": "needsAction"},
    ]
    monkeypatch.setattr(
        "app.integrations.google.registry.get_connector",
        lambda svc, u: _fake_conn(tasks),
    )
    monkeypatch.setattr(collect_service.llm_extractor, "is_enabled", lambda cfg: False)
    # Spy: collect must NOT auto-execute the writes.
    monkeypatch.setattr(
        collect_service.execution_policy, "run",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not auto-execute")),
    )

    state = {
        "calendar_context": {
            "last_incomplete_tasks": [
                {"id": "a", "title": "Buy milk", "task_list_id": "@default", "service": "tasks"},
                {"id": "b", "title": "Call bank", "task_list_id": "@default", "service": "tasks"},
                {"id": "c", "title": "Ship it", "task_list_id": "@default", "service": "tasks"},
            ],
        },
    }
    result = collect_service.collect(
        user, app.config, "can you please mark everything as done", state=state,
    )
    assert result["tool"] == "tasks_complete_task"
    assert result["complete"] is True
    assert result.get("requires_confirmation") is True
    assert result.get("executed") is not True
    assert result["payload"].get("complete_all") is True
    assert result["payload"].get("task_ids") == ["a", "b", "c"]
    assert result["payload"].get("count") == 3
    msg = (result.get("message") or "").lower()
    assert "3" in msg and "confirm" in msg
    # Must not look like the list inventory reply.
    assert "buy milk" not in msg or "ready to mark" in msg


def test_mark_all_done_with_history_count_not_relist(app, make_user, monkeypatch):
    """After 'you have 57 tasks', mark-all must confirm — not return the same list."""
    user = make_user()
    _connect_tasks(user)
    tasks = [{"id": str(i), "title": f"T{i}", "status": "needsAction"} for i in range(5)]
    monkeypatch.setattr(
        "app.integrations.google.registry.get_connector",
        lambda svc, u: _fake_conn(tasks),
    )
    monkeypatch.setattr(collect_service.llm_extractor, "is_enabled", lambda cfg: False)
    monkeypatch.setattr(
        collect_service.conversation_context, "load_recent_messages",
        lambda *a, **k: [
            SimpleNamespace(role="user", text="how many tasks I have which are not done"),
            SimpleNamespace(
                role="assistant",
                text="You have 57 tasks:\nT0\nT1\n…and 52 more.",
            ),
        ],
    )
    monkeypatch.setattr(
        collect_service.conversation_context, "build_history_text",
        lambda msgs: "\n".join(f"{m.role}: {m.text}" for m in msgs),
    )
    monkeypatch.setattr(
        collect_service.execution_policy, "run",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not auto-execute")),
    )

    result = collect_service.collect(
        user, app.config, "mark all as done", state={}, conversation_id="conv1",
    )
    assert result["tool"] == "tasks_complete_task"
    assert result.get("requires_confirmation") is True
    assert result["payload"].get("complete_all") is True
    assert len(result["payload"].get("task_ids") or []) == 5
    text = (result.get("message") or "").lower()
    assert "confirm" in text
    assert "you have 5 tasks" not in text


def test_bulk_approve_loops_each_task_id(app, make_user, monkeypatch):
    user = make_user()
    calls = []

    def fake_run(u, tool, params, confirmed=False):
        calls.append({"tool": tool, "params": dict(params), "confirmed": confirmed})
        return {"mode": "write", "tool": tool, "executed": True, "result": {"status": "completed"}}

    monkeypatch.setattr(collect_service.execution_policy, "run", fake_run)
    out = collect_service.run_task_complete_writes(
        user, "tasks_complete_task",
        {"complete_all": True, "task_ids": ["a", "b", "c"], "task_list_id": "@default"},
        confirmed=True,
    )
    assert out["result"]["completed_count"] == 3
    assert [c["params"]["task_id"] for c in calls] == ["a", "b", "c"]
    assert all(c["confirmed"] for c in calls)
