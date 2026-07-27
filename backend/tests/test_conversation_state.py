"""ConversationState v1 adapters + dual-read/write parity (PR2).

Flag off = legacy-only behaviour. Flag on = adapters write/read
``conversation_state_v1`` alongside ``email_context`` / ``calendar_context``
without changing the shapes callers already consume.
"""
from __future__ import annotations

import logging

from app.automation import collect_service, conversation_state as cs
from app.models.conversation import Conversation


EMAIL_RESULTS = [
    {
        "message_id": "m1",
        "thread_id": "t1",
        "subject": "Invoice",
        "from": "a@b.com",
        "date": "Mon",
    },
    {
        "message_id": "m2",
        "thread_id": "t2",
        "subject": "Hello",
        "from": "c@d.com",
        "date": "Tue",
    },
]


def test_email_adapter_roundtrip():
    email_ctx = {
        "results": EMAIL_RESULTS,
        "total": 5,
        "query": "is:unread",
    }
    ars = cs.email_context_to_active_result_set(email_ctx, result_set_id="ars_fixed")
    assert ars is not None
    assert ars.kind == "email_list"
    assert ars.source == "gmail"
    assert ars.id == "ars_fixed"
    assert ars.total == 5
    assert ars.query == "is:unread"
    assert [i.id for i in ars.items] == ["m1", "m2"]
    assert ars.complete is False  # total 5 > displayed 2

    back = cs.active_result_set_to_email_context(ars)
    assert back["results"] == EMAIL_RESULTS
    assert back["total"] == 5
    assert back["query"] == "is:unread"


def test_calendar_search_adapter_roundtrip():
    cal = {
        "last_search_results": [
            {"id": "e1", "summary": "Standup", "start": "10:00"},
            {"id": "e2", "summary": "1:1", "start": "11:00"},
        ],
        "active_event": {"id": "e1", "summary": "Standup"},
        "lastWindow": {"day": "tomorrow"},
    }
    ars = cs.calendar_search_to_active_result_set(cal, result_set_id="ars_cal")
    assert ars is not None
    assert ars.kind == "calendar_event_list"
    assert [i.id for i in ars.items] == ["e1", "e2"]
    assert cs.active_result_set_to_calendar_search(ars)[0]["summary"] == "Standup"

    scalars = cs.calendar_memory_scalars(cal)
    assert scalars["active_event"]["id"] == "e1"
    assert scalars["lastWindow"]["day"] == "tomorrow"
    assert "last_search_results" not in scalars


def test_incomplete_tasks_adapter_roundtrip():
    cal = {
        "last_incomplete_tasks": [
            {"id": "t1", "title": "Buy milk", "task_list_id": "@default",
             "service": "tasks"},
        ],
    }
    ars = cs.incomplete_tasks_to_active_result_set(cal, result_set_id="ars_task")
    assert ars is not None
    assert ars.kind == "task_list"
    back = cs.active_result_set_to_incomplete_tasks(ars)
    assert back[0]["id"] == "t1"
    assert back[0]["title"] == "Buy milk"


def test_build_state_from_legacy_composes_all_kinds():
    email_ctx = {"results": EMAIL_RESULTS, "total": 2, "query": "is:unread"}
    cal = {
        "last_search_results": [{"id": "e1", "summary": "Standup"}],
        "last_incomplete_tasks": [{"id": "t1", "title": "X", "service": "tasks"}],
        "active_event": {"id": "e1", "summary": "Standup"},
        "lastWindow": {"day": "today"},
    }
    state = cs.build_state_from_legacy(email_ctx=email_ctx, calendar_ctx=cal)
    assert state.version == 1
    assert state.active_source == "gmail"
    assert state.active_result_set.kind == "email_list"
    kinds = {state.active_result_set.kind, *(r.kind for r in state.recent_result_sets)}
    assert kinds == {"email_list", "calendar_event_list", "task_list"}
    assert state.calendar_memory["active_event"]["id"] == "e1"

    # Serialize → deserialize preserves
    again = cs.ConversationState.from_dict(state.to_dict())
    assert cs.email_context_from_state(again)["results"] == EMAIL_RESULTS
    rebuilt_cal = cs.calendar_context_from_state(again)
    assert rebuilt_cal["last_search_results"][0]["id"] == "e1"
    assert rebuilt_cal["last_incomplete_tasks"][0]["id"] == "t1"
    assert rebuilt_cal["lastWindow"]["day"] == "today"


def test_tool_decision_logs_at_debug(caplog):
    with caplog.at_level(logging.DEBUG, logger="app.automation.conversation_state"):
        cs.log_tool_decision(cs.ToolDecision(
            intent="email_cache_followup",
            source="gmail",
            why_tool_required="analysis_over_active_email_set",
            active_result_set_id="ars_1",
            resolved_entity_ids=["m1"],
        ))
    assert any("tool_decision" in r.message for r in caplog.records)
    assert any("analysis_over_active_email_set" in r.message for r in caplog.records)


def test_dual_write_email_when_flag_on(app, make_user):
    """TestConfig enables V2: remember writes legacy + conversation_state_v1."""
    assert app.config["CONTEXT_AWARE_TOOL_ROUTING_V2"] is True
    user = make_user()
    conv = Conversation(user_id=str(user.id)).save()
    cid = str(conv.id)

    collect_service._remember_email_context(
        cid, EMAIL_RESULTS, total=2, query="is:unread",
    )
    conv.reload()
    assert conv.email_context["results"] == EMAIL_RESULTS
    assert conv.conversation_state_v1
    state = cs.ConversationState.from_dict(conv.conversation_state_v1)
    assert state.active_result_set.kind == "email_list"
    assert [i.id for i in state.active_result_set.items] == ["m1", "m2"]

    recalled = collect_service._recall_email_context(cid)
    assert recalled["results"] == EMAIL_RESULTS
    assert recalled["total"] == 2
    assert recalled["query"] == "is:unread"


def test_dual_read_prefers_v1_email_when_legacy_cleared(app, make_user):
    """If only conversation_state_v1 has the email set, recall still works."""
    user = make_user()
    conv = Conversation(user_id=str(user.id)).save()
    cid = str(conv.id)
    collect_service._remember_email_context(cid, EMAIL_RESULTS, total=2)
    # Simulate a partial migrate / wipe of legacy only
    Conversation.objects(id=cid).update_one(unset__email_context=1)
    conv.reload()
    assert not conv.email_context
    assert conv.conversation_state_v1

    recalled = collect_service._recall_email_context(cid)
    assert recalled is not None
    assert [r["message_id"] for r in recalled["results"]] == ["m1", "m2"]


def test_flag_off_skips_v1_write(app, make_user, monkeypatch):
    monkeypatch.setitem(app.config, "CONTEXT_AWARE_TOOL_ROUTING_V2", False)
    user = make_user()
    conv = Conversation(user_id=str(user.id)).save()
    cid = str(conv.id)

    collect_service._remember_email_context(cid, EMAIL_RESULTS, total=2)
    conv.reload()
    assert conv.email_context["results"] == EMAIL_RESULTS
    assert not conv.conversation_state_v1
    assert collect_service._recall_email_context(cid) == {
        "results": EMAIL_RESULTS, "total": 2,
    }


def test_dual_write_calendar_lists(app, make_user):
    user = make_user()
    conv = Conversation(user_id=str(user.id)).save()
    cid = str(conv.id)
    cal = {
        "last_search_results": [
            {"id": "e1", "summary": "Standup", "start": "10:00"},
        ],
        "active_event": {"id": "e1", "summary": "Standup"},
        "last_incomplete_tasks": [
            {"id": "t1", "title": "Ship PR2", "service": "tasks"},
        ],
        "lastWindow": {"day": "tomorrow"},
    }
    collect_service._remember_calendar_context(cid, cal)
    conv.reload()
    assert conv.calendar_context["active_event"]["id"] == "e1"
    assert conv.conversation_state_v1

    recalled = collect_service._recall_calendar_context(cid)
    assert recalled["last_search_results"][0]["id"] == "e1"
    assert recalled["last_incomplete_tasks"][0]["id"] == "t1"
    assert recalled["lastWindow"]["day"] == "tomorrow"
    assert recalled["active_event"]["id"] == "e1"


def test_flag_off_email_parity_unchanged_vs_legacy_only(app, make_user, monkeypatch):
    """With flag off, recall shape matches a pure legacy write (no v1)."""
    monkeypatch.setitem(app.config, "CONTEXT_AWARE_TOOL_ROUTING_V2", False)
    user = make_user()
    conv = Conversation(user_id=str(user.id)).save()
    cid = str(conv.id)
    collect_service._remember_email_context(
        cid, EMAIL_RESULTS, total=7, query="from:natalie",
    )
    assert collect_service._recall_email_context(cid) == {
        "results": EMAIL_RESULTS, "total": 7, "query": "from:natalie",
    }


def test_cached_followup_logs_tool_decision_when_v2(app, make_user, caplog):
    user = make_user()
    conv = Conversation(user_id=str(user.id)).save()
    collect_service._remember_email_context(str(conv.id), EMAIL_RESULTS, total=2)
    email_ctx = collect_service._recall_email_context(str(conv.id))
    with caplog.at_level(logging.DEBUG, logger="app.automation.conversation_state"):
        env = collect_service._cached_email_followup_reply(
            app.config, user, "Which should I read first?", email_ctx, None, None,
        )
    assert env is not None
    assert env["reply"] == "email_result"
    assert any("tool_decision" in r.message for r in caplog.records)
    assert any(
        "analysis_over_active_email_set" in r.message for r in caplog.records
    )
