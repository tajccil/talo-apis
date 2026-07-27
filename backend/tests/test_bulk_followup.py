"""Bulk follow-ups after a list/count: act (or refuse) — never re-list.

Covers Tasks/To Do bulk-complete (real write) and mail mark-read/archive
(unsupported — clear reply, not another unread dump).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.automation import collect_service, intent_router
from app.integrations.core import crypto, scope_registry
from app.models import ConnectedAccount


def _connect(user, provider, service, account_id="a1"):
    scopes = list(scope_registry.scopes_for(service))
    return ConnectedAccount(
        user_id=str(user.id), provider=provider,
        provider_account_id=account_id,
        granted_scopes=scopes,
        connection_status="active",
        encrypted_refresh_token=crypto.encrypt("rt"),
    ).save()


def _fake_conn(tasks):
    return SimpleNamespace(execute_read_action=lambda action, params: {"tasks": tasks})


# --- shared detection -------------------------------------------------------

@pytest.mark.parametrize("msg,kind", [
    ("mark everything as done", "task_complete"),
    ("complete all tasks", "task_complete"),
    ("mark all as read", "mail_mutate"),
    ("mark everything as read", "mail_mutate"),
    ("archive all emails", "mail_mutate"),
    ("clear all unread messages", "mail_mutate"),
    ("how many unread", None),
    ("how many tasks not done", None),
])
def test_classify_bulk_followup(msg, kind):
    assert intent_router.classify_bulk_followup(msg) == kind


def test_archive_all_alone_is_ambiguous_not_mail_mutate():
    assert intent_router.is_bulk_mail_mutate("archive all") is False
    assert intent_router.is_bulk_mail_ambiguous("archive all") is True


# --- mail: unsupported clear reply, never re-list ---------------------------

@pytest.mark.parametrize("msg", [
    "mark everything as read",
    "mark all as read",
    "mark all emails as read",
    "archive all emails",
])
def test_mark_all_read_refuses_without_relisting(app, make_user, monkeypatch, msg):
    user = make_user()
    _connect(user, "google", "gmail")
    monkeypatch.setattr(collect_service.llm_extractor, "is_enabled", lambda cfg: False)
    # If collect wrongly routes to list_unread, this would be called.
    monkeypatch.setattr(
        collect_service, "_email_read_answer",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not re-list mail")),
    )

    result = collect_service.collect(user, app.config, msg, state={})
    assert result.get("reply") == "mail_bulk_unsupported"
    text = (result.get("message") or "").lower()
    assert "can't mark" in text or "can't" in text
    assert "read" in text or "archive" in text
    assert "you have" not in text
    assert result.get("tool") not in (
        "gmail_list_unread", "outlook_mail_list_unread",
        "gmail_search_messages", "gmail_count_messages",
    )


def test_mark_all_read_after_unread_count_not_relist(app, make_user, monkeypatch):
    user = make_user()
    _connect(user, "google", "gmail")
    monkeypatch.setattr(collect_service.llm_extractor, "is_enabled", lambda cfg: False)
    monkeypatch.setattr(
        collect_service.conversation_context, "load_recent_messages",
        lambda *a, **k: [
            SimpleNamespace(role="user", text="how many unread emails"),
            SimpleNamespace(role="assistant", text="You have 42 unread emails in your inbox."),
        ],
    )
    monkeypatch.setattr(
        collect_service.conversation_context, "build_history_text",
        lambda msgs: "\n".join(f"{m.role}: {m.text}" for m in msgs),
    )

    result = collect_service.collect(
        user, app.config, "mark everything as read", state={}, conversation_id="c1",
    )
    assert result.get("reply") == "mail_bulk_unsupported"
    assert "42" not in (result.get("message") or "")


def test_archive_all_with_mail_history_refuses(app, make_user, monkeypatch):
    user = make_user()
    _connect(user, "google", "gmail")
    monkeypatch.setattr(collect_service.llm_extractor, "is_enabled", lambda cfg: False)
    monkeypatch.setattr(
        collect_service.conversation_context, "load_recent_messages",
        lambda *a, **k: [
            SimpleNamespace(role="user", text="show unread"),
            SimpleNamespace(role="assistant", text="Here are your unread emails."),
        ],
    )
    monkeypatch.setattr(
        collect_service.conversation_context, "build_history_text",
        lambda msgs: "\n".join(f"{m.role}: {m.text}" for m in msgs),
    )

    result = collect_service.collect(
        user, app.config, "archive all", state={}, conversation_id="c2",
    )
    assert result.get("reply") == "mail_bulk_unsupported"


# --- microsoft to-do: same bulk-complete bind as Google Tasks --------------

def test_microsoft_todo_bulk_complete_confirms(app, make_user, monkeypatch):
    user = make_user()
    _connect(user, "microsoft", "microsoft_todo", "m1")
    tasks = [
        {"id": "t1", "title": "A", "status": "notStarted"},
        {"id": "t2", "title": "B", "status": "notStarted"},
    ]
    monkeypatch.setattr(
        "app.integrations.microsoft.registry.get_connector",
        lambda svc, u: _fake_conn(tasks),
    )
    monkeypatch.setattr(collect_service.llm_extractor, "is_enabled", lambda cfg: False)
    monkeypatch.setattr(
        collect_service.execution_policy, "run",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not auto-execute")),
    )

    state = {
        "calendar_context": {
            "last_incomplete_tasks": [
                {"id": "t1", "title": "A", "task_list_id": "list1", "service": "microsoft_todo"},
                {"id": "t2", "title": "B", "task_list_id": "list1", "service": "microsoft_todo"},
            ],
        },
    }
    result = collect_service.collect(
        user, app.config, "mark everything as done", state=state,
    )
    assert result["tool"] == "microsoft_todo_complete_task"
    assert result.get("requires_confirmation") is True
    assert result["payload"].get("complete_all") is True
    assert result["payload"].get("task_ids") == ["t1", "t2"]
    assert "confirm" in (result.get("message") or "").lower()
