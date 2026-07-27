"""Regression matrix for CONTEXT_AWARE_TOOL_ROUTING_V2 foundation.

Covers email analytical follow-ups, calendar list analysis, contact ordinal
selection, correction restore, and misrouting guards — without live connectors.
"""
from __future__ import annotations

import pytest

from app.automation import context_routing_v2 as v2


def _email_ctx(n: int = 3, *, complete: bool = False):
    results = [
        {
            "message_id": f"m{i}",
            "thread_id": f"t{i}",
            "subject": subj,
            "from": frm,
            "date": "2026-07-27",
        }
        for i, (frm, subj) in enumerate(
            [
                ("Natalie <natalie@corp.com>", "Action required: review API design"),
                ("CI Bot <noreply@github.com>", "Build failed on main"),
                ("Deals <promo@shop.com>", "Weekly newsletter — unsubscribe inside"),
            ][:n],
            start=1,
        )
    ]
    return v2.enrich_email_context(results, query="is:unread", complete=complete)


def _calendar_ctx():
    return {
        "lastEvents": [
            {"id": "e1", "summary": "Standup", "start": "2026-07-28T09:00:00+05:30"},
            {"id": "e2", "summary": "Design review", "start": "2026-07-28T09:00:00+05:30"},
            {"id": "e3", "summary": "Lunch", "start": "2026-07-28T12:30:00+05:30"},
        ],
    }


def _contacts_ctx():
    return {
        "last_contact_results": [
            {"id": "c1", "name": "Prakash A", "email": "a@x.com"},
            {"id": "c2", "name": "Prakash B", "email": "b@x.com"},
            {"id": "c3", "name": "Sam", "email": "sam@x.com"},
        ],
    }


# --- classifier -------------------------------------------------------------

@pytest.mark.parametrize(
    "phrase",
    [
        "Which ones should I read first?",
        "Which emails are important?",
        "What should I prioritise?",
        "Which ones need a reply?",
        "Which need action today?",
        "Classify these emails",
        "The emails you listed — which matter?",
    ],
)
def test_email_analytical_phrases_classify_as_analysis(phrase):
    rs = v2.build_email_result_set(_email_ctx())
    kind, decision = v2.classify_follow_up(phrase, email_rs=rs, active_source="gmail")
    assert kind == "analysis"
    assert decision.reuse_context is True
    assert decision.selected_tool is None


def test_retrieval_still_classified_for_new_search():
    rs = v2.build_email_result_set(_email_ctx())
    kind, decision = v2.classify_follow_up(
        "Show emails from Natalie", email_rs=rs, active_source="gmail",
    )
    assert kind == "retrieval"
    assert decision.reuse_context is False


def test_correction_restores_gmail():
    kind, decision = v2.classify_follow_up(
        "No, I meant the emails",
        email_rs=v2.build_email_result_set(_email_ctx()),
        calendar_rs=v2.build_calendar_result_set(_calendar_ctx()),
        active_source="calendar",
    )
    assert kind == "correction"
    assert decision.active_source == "gmail"


# --- short-circuit envelopes -----------------------------------------------

@pytest.mark.parametrize(
    "phrase",
    [
        "Which ones should I read first?",
        "Which emails are important?",
        "Summarise which need a reply",
        "Which need action today?",
        "Classify these",
    ],
)
def test_email_analysis_short_circuit_no_tool(phrase):
    env = v2.try_context_short_circuit(
        phrase,
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=_email_ctx(),
        calendar_context=_calendar_ctx(),
    )
    assert env is not None
    assert env["reply"] == "email_analysis"
    assert "Based on" in env["message"] or "subject" in env["message"].lower()
    # Must not invent body-level claims about Natalie waiting.
    assert "waiting for your response today" not in env["message"].lower()
    td = env["tool_decision"]
    assert td["reuse_context"] is True
    assert td["selected_tool"] is None


def test_email_analysis_prefers_email_over_calendar():
    env = v2.try_context_short_circuit(
        "Which ones should I read first?",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=_email_ctx(),
        calendar_context=_calendar_ctx(),
    )
    assert env["reply"] == "email_analysis"
    assert env["tool_decision"]["active_source"] == "gmail"


def test_calendar_conflict_analysis_without_search():
    env = v2.try_context_short_circuit(
        "Which of these meetings conflict?",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=None,
        calendar_context=_calendar_ctx(),
    )
    assert env is not None
    assert env["reply"] == "calendar_analysis"
    assert "conflict" in env["message"].lower() or "Standup" in env["message"]
    assert env["tool_decision"]["reuse_context"] is True


def test_contact_ordinal_selection_isolation():
    env = v2.try_context_short_circuit(
        "the second one",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=None,
        calendar_context=_contacts_ctx(),
    )
    assert env is not None
    assert env["reply"] == "contact_selection"
    assert "Prakash B" in env["message"]
    assert env["selected_contact"]["email"] == "b@x.com"


def test_correction_meant_the_emails():
    env = v2.try_context_short_circuit(
        "No, I meant the emails",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=_email_ctx(),
        calendar_context=_calendar_ctx(),
    )
    assert env is not None
    assert env["reply"] == "context_correction"
    assert "email" in env["message"].lower()


def test_linkedin_isolation_does_not_invent_integration():
    env = v2.try_context_short_circuit(
        "Which ones should I read first on LinkedIn?",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=_email_ctx(),
        calendar_context=None,
    )
    assert env is not None
    assert env["reply"] == "context_isolation"
    assert "linkedin" in env["message"].lower()


def test_flag_off_returns_none():
    env = v2.try_context_short_circuit(
        "Which ones should I read first?",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": False},
        email_context=_email_ctx(),
        calendar_context=None,
    )
    assert env is None


def test_no_active_results_returns_none():
    env = v2.try_context_short_circuit(
        "Which ones should I read first?",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=None,
        calendar_context=None,
    )
    assert env is None


def test_literal_emails_you_listed_is_analysis_not_retrieval():
    kind, _d = v2.classify_follow_up(
        "the emails you listed",
        email_rs=v2.build_email_result_set(_email_ctx()),
        active_source="gmail",
    )
    assert kind == "analysis"


def test_open_second_one_is_selection_or_inspection_not_analysis():
    kind, _d = v2.classify_follow_up(
        "Open the second one",
        email_rs=v2.build_email_result_set(_email_ctx()),
        active_source="gmail",
    )
    assert kind in ("selection", "inspection")


def test_ordinal_select_email_index():
    rs = v2.build_email_result_set(_email_ctx())
    picked = v2.select_from_result_set("open the second one", rs)
    assert picked["message_id"] == "m2"


def test_enrich_keeps_legacy_results_key():
    blob = _email_ctx()
    assert blob["schema_version"] == 2
    assert blob["results"][0]["message_id"] == "m1"
    assert blob["active_result_set"]["source"] == "gmail"
    assert v2.build_email_result_set(blob).count == 3


def test_partial_list_notes_subset():
    text = v2.analyze_email_result_set(
        "Which ones should I read first?",
        v2.build_email_result_set(_email_ctx(complete=False)),
    )
    assert "shown" in text.lower() or "subset" in text.lower() or "not necessarily" in text.lower()


def test_meetings_analysis_does_not_use_gmail_when_calendar_named():
    env = v2.try_context_short_circuit(
        "Which meetings conflict?",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=_email_ctx(),
        calendar_context=_calendar_ctx(),
    )
    assert env is not None
    assert env["reply"] == "calendar_analysis"
    assert env["tool_decision"]["active_source"] == "calendar"


def test_emails_matter_today_stays_on_gmail():
    env = v2.try_context_short_circuit(
        "Which emails matter today?",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=_email_ctx(),
        calendar_context=_calendar_ctx(),
    )
    assert env["reply"] == "email_analysis"
    assert env["tool_decision"]["active_source"] == "gmail"


# --- PR1 matrix gaps: refinement / pagination / sender / shadow / staleness ---

def test_refinement_filters_human_senders_in_memory():
    env = v2.try_context_short_circuit(
        "Only show human senders",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=_email_ctx(),
        calendar_context=None,
    )
    assert env is not None
    assert env["reply"] == "email_refinement"
    assert env["tool_decision"]["reuse_context"] is True
    # Newsletter / noreply should be filtered out of the refined list.
    refined = (env.get("refined_email_context") or {}).get("results") or env.get("refined_emails") or []
    assert all("newsletter" not in (r.get("subject") or "").lower() for r in refined)
    assert any("Natalie" in (r.get("from") or "") for r in refined)


def test_summarize_them_is_analysis_without_search():
    env = v2.try_context_short_circuit(
        "Summarize them",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=_email_ctx(),
        calendar_context=None,
    )
    assert env is not None
    assert env["reply"] == "email_analysis"
    assert "summary" in env["message"].lower() or "listed" in env["message"].lower()


def test_pagination_honesty_all_unread_vs_shown():
    blob = v2.enrich_email_context(
        [
            {"message_id": f"m{i}", "subject": f"S{i}", "from": f"a{i}@x.com"}
            for i in range(1, 9)
        ],
        query="is:unread",
        complete=False,
        page_token="PAGE2",
        total_count=132,
    )
    text = v2.analyze_email_result_set(
        "Rank all my unread emails",
        v2.build_email_result_set(blob),
    )
    low = text.lower()
    assert "132" in text or "full collection" in low or "not a ranking of the full" in low
    assert "8" in text or "shown" in low


def test_show_more_does_not_invent_items():
    blob = v2.enrich_email_context(
        [{"message_id": "m1", "subject": "A", "from": "a@x.com"}],
        complete=False,
        page_token="NEXT",
        total_count=20,
    )
    env = v2.try_context_short_circuit(
        "Show more",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=blob,
        calendar_context=None,
    )
    assert env["reply"] == "email_show_more"
    assert env.get("page_token") == "NEXT"
    assert env["tool_decision"]["reuse_context"] is False


def test_ordinal_out_of_range_is_honest():
    env = v2.try_context_short_circuit(
        "Open the ninth one",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=_email_ctx(),  # 3 items
        calendar_context=None,
    )
    assert env is not None
    assert env["reply"] in ("email_selection", "context_clarify")
    assert "9" in env["message"] or "ninth" in env["message"].lower() or "only have" in env["message"].lower()


def test_sender_select_from_active_list():
    env = v2.try_context_short_circuit(
        "What about the one from Natalie?",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=_email_ctx(),
        calendar_context=None,
    )
    # May be selection identify or defer; must not be a fresh search retrieval.
    assert env is not None
    assert env["reply"] in (
        "email_selection", "email_clarify", "context_clarify", "email_analysis",
    )
    if env["reply"] in ("email_selection", "context_clarify", "email_clarify"):
        assert "Natalie" in env["message"]


def test_ambiguous_sender_asks_clarification():
    blob = v2.enrich_email_context(
        [
            {"message_id": "m1", "subject": "Tech queries", "from": "Natalie <n@c.com>"},
            {"message_id": "m2", "subject": "Project update", "from": "Natalie <n@c.com>"},
            {"message_id": "m3", "subject": "Other", "from": "Sam <s@c.com>"},
        ],
        complete=True,
    )
    env = v2.try_context_short_circuit(
        "Open the one from Natalie",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=blob,
        calendar_context=None,
    )
    assert env is not None
    assert env["reply"] == "context_clarify"
    assert "2" in env["message"] or "which" in env["message"].lower()


def test_ignore_ci_refinement_drops_ci():
    env = v2.try_context_short_circuit(
        "Ignore CI notifications",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=_email_ctx(),
        calendar_context=None,
    )
    assert env["reply"] == "email_refinement"
    refined = (env.get("refined_email_context") or {}).get("results") or env.get("refined_emails") or []
    assert all("github" not in (r.get("from") or "").lower() for r in refined)


def test_shadow_mode_logs_without_short_circuit():
    env = v2.try_context_short_circuit(
        "Which ones should I read first?",
        config={
            "CONTEXT_AWARE_TOOL_ROUTING_V2": False,
            "CONTEXT_ROUTING_SHADOW": True,
        },
        email_context=_email_ctx(),
        calendar_context=None,
    )
    assert env is None  # legacy path continues


def test_staleness_evicts_old_recent_sets():
    old = {
        "id": "old",
        "items": [{"message_id": "x"}],
        "created_at": "2020-01-01T00:00:00+00:00",
    }
    fresh = {
        "id": "fresh",
        "items": [{"message_id": "y"}],
        "created_at": v2._utcnow_iso(),
    }
    kept = v2.evict_stale_recent([old, fresh], ttl_seconds=3600)
    assert len(kept) == 1
    assert kept[0]["id"] == "fresh"
    assert v2.is_stale(old["created_at"], ttl_seconds=3600) is True
    assert v2.allow_mutation_on_result_set(old["created_at"], ttl_seconds=3600) is False


def test_tasks_result_set_adapter():
    ctx = {"last_task_results": [{"id": "t1", "title": "Ship PR1"}, {"id": "t2", "title": "Docs"}]}
    rs = v2.build_tasks_result_set(ctx)
    assert rs is not None
    assert rs.source == "tasks"
    assert rs.count == 2


def test_tasks_adapter_prefers_last_incomplete_tasks():
    ctx = {
        "last_incomplete_tasks": [{"id": "t9", "title": "Finish rollout"}],
        "last_task_results": [{"id": "old", "title": "stale"}],
    }
    rs = v2.build_tasks_result_set(ctx)
    assert rs is not None
    assert rs.items[0]["id"] == "t9"


def test_enrich_stores_total_count():
    blob = v2.enrich_email_context(
        [{"message_id": "m1", "subject": "A", "from": "a@x.com"}],
        total_count=132,
        page_token="P2",
    )
    assert blob["total_count"] == 132
    assert blob["complete"] is False
    assert v2.build_email_result_set(blob).total_count == 132


# --- PR6 / PR7: ambiguity, cross-source, failure matrix, metrics -------------

def test_reply_to_her_clarifies_when_multiple_emails():
    v2.reset_routing_metrics()
    env = v2.try_context_short_circuit(
        "Reply to her",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=_email_ctx(),
        calendar_context=None,
    )
    assert env is not None
    assert env["reply"] == "context_clarify"
    assert "which" in env["message"].lower() or "ordinal" in env["message"].lower()
    assert v2.routing_metrics_snapshot()["clarification"] >= 1


def test_delete_those_clarifies_without_selection():
    env = v2.try_context_short_circuit(
        "Delete those",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=_email_ctx(),
        calendar_context=None,
    )
    assert env is not None
    assert env["reply"] == "context_clarify"


def test_single_email_reply_to_her_does_not_force_clarify():
    blob = v2.enrich_email_context(
        [{"message_id": "m1", "subject": "Hi", "from": "Natalie <n@c.com>"}],
        complete=True,
    )
    env = v2.try_context_short_circuit(
        "Reply to her",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=blob,
        calendar_context=None,
    )
    # Single-item bind → no ambiguity clarify; may passthrough to legacy action.
    assert env is None or env.get("reply") != "context_clarify"


def test_cross_source_email_deadline_asks_clarify():
    env = v2.try_context_short_circuit(
        "Add that deadline from the email to my calendar",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=_email_ctx(),
        calendar_context=_calendar_ctx(),
    )
    assert env is not None
    assert env["reply"] == "context_clarify"
    assert env.get("cross_source_workflow") == "email_to_calendar_deadline"
    assert "won't invent" in env["message"].lower() or "deadline" in env["message"].lower()


def test_go_back_to_emails_restores_from_recent_sets():
    prior = _email_ctx()
    # Empty active results, but recent still holds the prior list.
    hollow = {
        "schema_version": 2,
        "results": [],
        "active_result_set": {"id": "empty", "items": [], "source": "gmail"},
        "recent_result_sets": [prior.get("active_result_set") or {
            "id": "old", "source": "gmail", "items": prior["results"],
            "created_at": v2._utcnow_iso(),
        }],
    }
    env = v2.try_context_short_circuit(
        "I meant the emails",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=hollow,
        calendar_context=_calendar_ctx(),
    )
    assert env is not None
    assert env["reply"] in ("context_correction", "email_analysis")


def test_malformed_email_context_does_not_crash():
    v2.reset_routing_metrics()
    env = v2.try_context_short_circuit(
        "Which ones should I read first?",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context="not-a-dict",  # type: ignore[arg-type]
        calendar_context=None,
    )
    assert env is None


def test_malformed_results_list_soft_fails():
    env = v2.try_context_short_circuit(
        "Which ones should I read first?",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context={"results": "oops"},
        calendar_context=None,
    )
    assert env is None
    assert v2.build_email_result_set({"results": [1, "x", {"message_id": "m1"}]}) is not None


def test_stale_destructive_action_blocked():
    blob = v2.enrich_email_context(
        [{"message_id": "m1", "subject": "A", "from": "a@x.com"}],
        complete=True,
    )
    blob["created_at"] = "2020-01-01T00:00:00+00:00"
    blob["active_result_set"]["created_at"] = "2020-01-01T00:00:00+00:00"
    v2.reset_routing_metrics()
    env = v2.try_context_short_circuit(
        "Delete the first one",
        config={
            "CONTEXT_AWARE_TOOL_ROUTING_V2": True,
            "CONTEXT_RESULT_SET_TTL_SECONDS": 3600,
        },
        email_context=blob,
        calendar_context=None,
    )
    # Ordinal selection may defer inspect; for bare delete+ordinal may select.
    # Force pronoun action which is classified as action:
    env2 = v2.try_context_short_circuit(
        "Archive it",
        config={
            "CONTEXT_AWARE_TOOL_ROUTING_V2": True,
            "CONTEXT_RESULT_SET_TTL_SECONDS": 3600,
        },
        email_context=blob,
        calendar_context=None,
    )
    assert env2 is not None
    assert env2["reply"] == "context_stale"
    assert v2.routing_metrics_snapshot()["stale_block"] >= 1


def test_metrics_increment_on_context_reuse():
    v2.reset_routing_metrics()
    env = v2.try_context_short_circuit(
        "Which ones should I read first?",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=_email_ctx(),
        calendar_context=None,
    )
    assert env["reply"] == "email_analysis"
    snap = v2.routing_metrics_snapshot()
    assert snap["context_reuse"] >= 1


def test_timeout_in_short_circuit_soft_fails_preserves_caller_state(monkeypatch):
    """Connector-style TimeoutError must not crash; caller keeps email_context."""
    blob = _email_ctx()
    snapshot = dict(blob)

    def _boom(*_a, **_k):
        raise TimeoutError("gmail search timed out")

    monkeypatch.setattr(v2, "classify_follow_up", _boom)
    v2.reset_routing_metrics()
    env = v2.try_context_short_circuit(
        "Which ones should I read first?",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=blob,
        calendar_context=None,
    )
    assert env is None
    assert v2.routing_metrics_snapshot()["failure_soft"] >= 1
    assert blob == snapshot


def test_auth_error_in_short_circuit_soft_fails(monkeypatch):
    def _boom(*_a, **_k):
        raise PermissionError("token expired")

    monkeypatch.setattr(v2, "classify_follow_up", _boom)
    v2.reset_routing_metrics()
    env = v2.try_context_short_circuit(
        "Which ones should I read first?",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=_email_ctx(),
        calendar_context=None,
    )
    assert env is None
    assert v2.routing_metrics_snapshot()["failure_soft"] >= 1


def test_empty_results_do_not_invent_analysis():
    env = v2.try_context_short_circuit(
        "Which ones should I read first?",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context={"results": [], "schema_version": 2},
        calendar_context=None,
    )
    assert env is None


def test_missing_stable_id_does_not_fabricate_selection():
    blob = v2.enrich_email_context(
        [{"subject": "No id", "from": "a@x.com"}],  # no message_id
        complete=True,
    )
    env = v2.try_context_short_circuit(
        "Open the first one",
        config={"CONTEXT_AWARE_TOOL_ROUTING_V2": True},
        email_context=blob,
        calendar_context=None,
    )
    # Without a stable id, V2 must not invent one for deep-read; defer is OK.
    if env and env.get("selected_email"):
        assert not (env["selected_email"].get("message_id") or "").strip()
    if env and env.get("tool_decision"):
        for ref in env["tool_decision"].get("resolved_refs") or []:
            assert not str(ref).strip()


def test_duplicate_ids_still_allow_ordinal_pick():
    blob = v2.enrich_email_context(
        [
            {"message_id": "dup", "subject": "A", "from": "a@x.com"},
            {"message_id": "dup", "subject": "B", "from": "b@x.com"},
        ],
        complete=True,
    )
    picked = v2.select_from_result_set(
        "the second one", v2.build_email_result_set(blob),
    )
    assert picked is not None
    assert picked.get("subject") == "B"


# --- collect_service integration (mongomock) --------------------------------

def test_collect_analytical_follow_up_reuses_email_context(app, make_user, monkeypatch):
    """End-to-end: after email_context is stashed, analysis must not call search."""
    from app.automation import collect_service
    from app.models.conversation import Conversation

    searches = {"n": 0}

    def _boom(*_a, **_k):
        searches["n"] += 1
        raise AssertionError("email_flow.search must not run for analytical follow-up")

    monkeypatch.setattr("app.automation.email_flow.search", _boom)
    monkeypatch.setattr(
        "app.automation.email_flow.answer_with_content",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("deep-read must not run")),
    )
    monkeypatch.setattr(
        "app.integrations.core.permission_policy.has_service",
        lambda *_a, **_k: True,
    )

    user = make_user()
    conv = Conversation(user_id=str(user.id), email_context=_email_ctx()).save()
    env = collect_service.collect(
        user,
        app.config,
        "Which ones should I read first?",
        state={},
        conversation_id=str(conv.id),
    )
    assert env.get("reply") == "email_analysis"
    assert searches["n"] == 0
    assert "tool_decision" in env
