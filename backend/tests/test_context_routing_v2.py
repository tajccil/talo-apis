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
