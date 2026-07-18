"""Tests for the merged "what do I have today" calendar+tasks overview (US:
list every meeting/event/task in full, never a summarized count; merge Tasks
into the daily answer, not just calendar events)."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from app.automation import collect_service, daily_overview


# --- is_overview_request -----------------------------------------------------

def test_overview_request_matches_broad_daily_phrasing():
    for msg in ("what do I have today", "what do we have today", "what's my day look like",
                "how does my day look", "anything today", "what's happening today"):
        assert daily_overview.is_overview_request(msg) is True, msg


def test_overview_request_excludes_a_named_single_domain():
    for msg in ("what's on my calendar today", "what's my schedule today",
                "what tasks do I have", "what do I have on my agenda"):
        assert daily_overview.is_overview_request(msg) is False, msg


def test_overview_request_includes_other_days():
    # Other days are now supported (resolve_overview_date figures out which day).
    for msg in ("what do I have tomorrow", "what do I have next Monday",
                "what do I have on the 25th", "what's happening today"):
        assert daily_overview.is_overview_request(msg) is True, msg
    # Still excluded: a single named domain.
    assert daily_overview.is_overview_request("what's on my calendar tomorrow") is False


def test_resolve_overview_date():
    now = datetime(2026, 7, 19, 9, 0, tzinfo=ZoneInfo("UTC"))
    assert daily_overview.resolve_overview_date("what do I have today", now) == now.date()
    assert daily_overview.resolve_overview_date("what do I have tomorrow", now).isoformat() == "2026-07-20"
    assert daily_overview.resolve_overview_date("what do I have on the 25th", now).isoformat() == "2026-07-25"
    # A bare "what do I have" with no date word means today.
    assert daily_overview.resolve_overview_date("what do I have", now) == now.date()


# --- build_answer: merge/sort/empty -----------------------------------------

def _now():
    return datetime(2026, 7, 18, 9, 0, tzinfo=ZoneInfo("UTC"))


def test_build_answer_merges_calendar_and_tasks_in_time_order(app, make_user, monkeypatch):
    user = make_user()

    def fake_has_service(u, key):
        return key in ("calendar", "tasks")

    def fake_run_read(u, tool, params):
        if tool == "calendar_list_events":
            return {"events": [
                {"summary": "Client Meeting", "start": {"dateTime": "2026-07-18T14:00:00+00:00"}},
                {"summary": "Standup", "start": {"dateTime": "2026-07-18T09:00:00+00:00"}},
            ]}
        if tool == "tasks_list_tasks":
            return {"tasks": [{"title": "Ship report", "status": "needsAction", "due": "2026-07-18T00:00:00.000Z"}]}
        return {}

    monkeypatch.setattr(daily_overview.pp, "has_service", fake_has_service)
    monkeypatch.setattr(daily_overview.tool_registry, "run_read", fake_run_read)

    answer = daily_overview.build_answer(user, _now())
    assert "Task — Ship report" in answer
    assert "09:00 — Standup" in answer
    assert "14:00 — Client Meeting" in answer
    # Time order: the midnight-due task, then 9am, then 2pm.
    assert answer.index("Ship report") < answer.index("Standup") < answer.index("Client Meeting")


def test_build_answer_merges_google_and_outlook_calendar_shapes(app, make_user, monkeypatch):
    """Google and Outlook calendar connectors normalize to two different
    event shapes (summary/start{dateTime} vs title/start_time) -- both must
    render correctly in the same merged answer."""
    user = make_user()

    def fake_has_service(u, key):
        return key in ("calendar", "outlook_calendar")

    def fake_run_read(u, tool, params):
        if tool == "calendar_list_events":
            return {"events": [{"summary": "Standup", "start": {"dateTime": "2026-07-18T09:00:00+00:00"}}]}
        if tool == "outlook_calendar_list_events":
            return {"events": [{"title": "Design Review", "start_time": "2026-07-18T11:00:00.0000000"}]}
        return {}

    monkeypatch.setattr(daily_overview.pp, "has_service", fake_has_service)
    monkeypatch.setattr(daily_overview.tool_registry, "run_read", fake_run_read)

    answer = daily_overview.build_answer(user, _now())
    assert "09:00 — Standup" in answer
    assert "11:00 — Design Review" in answer


def test_build_answer_excludes_completed_and_undated_and_future_tasks(app, make_user, monkeypatch):
    user = make_user()

    def fake_has_service(u, key):
        return key == "tasks"

    def fake_run_read(u, tool, params):
        return {"tasks": [
            {"title": "Due today", "status": "needsAction", "due": "2026-07-18T00:00:00.000Z"},
            {"title": "Overdue", "status": "needsAction", "due": "2026-07-01T00:00:00.000Z"},
            {"title": "Future", "status": "needsAction", "due": "2026-08-01T00:00:00.000Z"},
            {"title": "Undated backlog", "status": "needsAction", "due": None},
            {"title": "Already done", "status": "completed", "due": "2026-07-18T00:00:00.000Z"},
        ]}

    monkeypatch.setattr(daily_overview.pp, "has_service", fake_has_service)
    monkeypatch.setattr(daily_overview.tool_registry, "run_read", fake_run_read)

    answer = daily_overview.build_answer(user, _now())
    assert "Due today" in answer
    assert "Overdue" in answer
    assert "Future" not in answer
    assert "Undated backlog" not in answer
    assert "Already done" not in answer


def test_build_answer_empty_when_nothing_connected(app, make_user, monkeypatch):
    user = make_user()
    monkeypatch.setattr(daily_overview.pp, "has_service", lambda u, key: False)
    assert daily_overview.build_answer(user, _now()) == "You have nothing on your calendar or task list today."


def test_build_answer_one_dead_provider_does_not_sink_the_answer(app, make_user, monkeypatch):
    user = make_user()

    def fake_has_service(u, key):
        return key in ("calendar", "outlook_calendar")

    def fake_run_read(u, tool, params):
        if tool == "calendar_list_events":
            raise RuntimeError("Google is down")
        if tool == "outlook_calendar_list_events":
            return {"events": [{"title": "Design Review", "start_time": "2026-07-18T11:00:00.0000000"}]}
        return {}

    monkeypatch.setattr(daily_overview.pp, "has_service", fake_has_service)
    monkeypatch.setattr(daily_overview.tool_registry, "run_read", fake_run_read)

    answer = daily_overview.build_answer(user, _now())
    assert "Design Review" in answer


# --- /collect integration ----------------------------------------------------

def test_collect_routes_broad_overview_to_the_merged_answer(app, make_user, monkeypatch):
    user = make_user()

    def fake_has_service(u, key):
        return key in ("calendar", "tasks")

    def fake_run_read(u, tool, params):
        if tool == "calendar_list_events":
            return {"events": [{"summary": "Standup", "start": {"dateTime": "2026-07-18T09:00:00+00:00"}}]}
        if tool == "tasks_list_tasks":
            return {"tasks": [{"title": "Ship report", "status": "needsAction", "due": "2026-07-18T00:00:00.000Z"}]}
        return {}

    monkeypatch.setattr(collect_service.pp, "has_service", fake_has_service)
    monkeypatch.setattr(collect_service.daily_overview.tool_registry, "run_read", fake_run_read)

    result = collect_service.collect(user, app.config, "what do I have today", state={})
    assert result["matched"] is False
    assert result["reply"] == "daily_overview"
    assert "Standup" in result["message"]
    assert "Ship report" in result["message"]
