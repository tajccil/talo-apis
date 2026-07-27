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


def test_enrich_stores_total_count():
    blob = v2.enrich_email_context(
        [{"message_id": "m1", "subject": "A", "from": "a@x.com"}],
        total_count=132,
        page_token="P2",
    )
    assert blob["total_count"] == 132
    assert blob["complete"] is False
    assert v2.build_email_result_set(blob).total_count == 132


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
