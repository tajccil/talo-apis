"""Task noun / plate-table idioms beat calendar "today" cues.

Regression: "How many tasks I have on table today?" must route to
tasks_list_tasks, never calendar_list_events — even after a schedule-day turn
where the LLM / lastWindow might bias toward meetings.
"""
from __future__ import annotations

from app.automation import (
    calendar_flow,
    collect_service as cs,
    domain_router,
    follow_up_classifier,
    intent_router,
)


def test_domain_tasks_beats_today_cue():
    for msg in (
        "How many tasks I have on table today?",
        "how many tasks do I have today",
        "tasks on my table today",
        "what do I have on my plate today",
        "what todos do I have today",
        "show my to-dos for today",
        "These are events I am asking about tasks",
        "these are events I meant tasks",
        "I am asking about tasks",
    ):
        assert domain_router.classify(msg) == "tasks", msg
        assert domain_router.is_tasks(msg), msg


def test_calendar_stays_for_meetings_without_task_cue():
    for msg in (
        "What meetings do I have today?",
        "what's on my calendar today",
        "any events today",
        "do I have meetings today?",
    ):
        assert domain_router.classify(msg) is None, msg
        assert not domain_router.is_tasks(msg), msg


def test_calendar_flow_skips_plate_table_idioms():
    assert calendar_flow.classify_calendar_intent(
        "what do I have on my plate today"
    ) is None
    assert calendar_flow.classify_calendar_intent(
        "what do I have on the table today"
    ) is None
    # Still calendar when no task idiom.
    assert calendar_flow.classify_calendar_intent(
        "what do I have on my calendar today"
    ) == "calendar_list_events"


def test_detect_tool_tasks_not_events(app, monkeypatch):
    """Deterministic: task noun → tasks tool; meetings → calendar."""
    with app.app_context():
        cfg = dict(app.config)
        monkeypatch.setitem(cfg, "KNOWLEDGE_SYNC_ENABLED", False)
        # Disable LLM so this asserts the keyword/domain path alone.
        monkeypatch.setattr(
            "app.automation.llm_extractor.is_enabled", lambda _c: False,
        )
        for msg in (
            "How many tasks I have on table today?",
            "how many tasks do I have today",
            "what do I have on my plate today",
            "what todos do I have today",
            "These are events I am asking about tasks",
        ):
            assert cs._detect_tool(cfg, msg) == "tasks_list_tasks", msg

        assert cs._detect_tool(cfg, "What meetings do I have today?") == (
            "calendar_list_events"
        )
        assert cs._detect_tool(cfg, "what's on my calendar today") == (
            "calendar_list_events"
        )


def test_llm_cannot_demote_tasks_ask_to_calendar(app, monkeypatch):
    """After a schedule-day history, LLM calendar bias must not win."""
    with app.app_context():
        cfg = dict(app.config)
        monkeypatch.setitem(cfg, "KNOWLEDGE_SYNC_ENABLED", False)
        monkeypatch.setattr(
            "app.automation.llm_extractor.is_enabled", lambda _c: True,
        )
        monkeypatch.setattr(
            "app.automation.llm_extractor.route",
            lambda *a, **k: {
                "tool": "calendar_list_events",
                "params": {},
                "reason": "today + prior schedule",
            },
        )
        msg = "How many tasks I have on table today?"
        hist = "User: what do I have today\nAssistant: Here are your meetings…"
        # Domain short-circuit returns before LLM — still tasks.
        assert cs._detect_tool(cfg, msg, history=hist) == "tasks_list_tasks"


def test_correction_classifier_switches_to_tasks():
    for msg in (
        "These are events I am asking about tasks",
        "I meant tasks",
        "I am asking about tasks",
        "these are events I meant tasks",
    ):
        d = follow_up_classifier.classify(
            msg, active_source="calendar", has_active_result_set=True,
        )
        assert d.intent == "integration_switch", (msg, d)
        assert d.source_hint == "tasks", (msg, d)


def test_intent_router_table_idiom():
    r = intent_router.route("How many tasks I have on table today?")
    assert r["suggestions"][0]["tool"] == "tasks_list_tasks"
    r2 = intent_router.route("What meetings do I have today?")
    assert r2["suggestions"][0]["tool"] == "calendar_list_events"
