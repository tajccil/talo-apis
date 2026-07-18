"""Unit tests for the Daily Brief tasks section (Epic E3).

Mocks the provider read tools + connection checks (never hits Google/Graph) and
pins the tz to UTC. Covers bucketing (overdue/today/upcoming/pending/completed),
overdue-first ordering, multi-provider aggregation, per-provider resilience,
completed-tail cap, and the empty (no provider connected) state.
"""
from __future__ import annotations

from datetime import date

import pytest

from app.brief.sections import tasks_section
from app.integrations.core import permission_policy as pp

TARGET = date(2026, 7, 18)


@pytest.fixture(autouse=True)
def _utc(app):
    app.config["DEFAULT_TIMEZONE"] = "UTC"


def _connect(monkeypatch, services):
    monkeypatch.setattr(pp, "has_service", lambda user, key: key in services)


def _google_returns(monkeypatch, tasks):
    def fake(user, name, params):
        if name == "tasks_list_tasks":
            return {"tasks": tasks}
        return {"tasks": []}
    monkeypatch.setattr(tasks_section.tool_registry, "run_read", fake)


def test_empty_when_no_task_provider_connected(app, make_user, monkeypatch):
    _connect(monkeypatch, set())
    assert tasks_section.build(make_user(), __import__("datetime").timezone.utc, TARGET) == []


def test_buckets_and_overdue_first(app, make_user, monkeypatch):
    from datetime import timezone
    _connect(monkeypatch, {"tasks"})
    _google_returns(monkeypatch, [
        {"id": "up", "title": "Upcoming", "status": "needsAction", "due": "2026-07-25T00:00:00Z"},
        {"id": "od", "title": "Overdue", "status": "needsAction", "due": "2026-07-10T00:00:00Z"},
        {"id": "td", "title": "Today", "status": "needsAction", "due": "2026-07-18T00:00:00Z"},
        {"id": "pd", "title": "No due", "status": "needsAction", "due": None},
        {"id": "dn", "title": "Done", "status": "completed", "due": "2026-07-18T00:00:00Z"},
    ])
    tasks = tasks_section.build(make_user(), timezone.utc, TARGET)
    buckets = [t["bucket"] for t in tasks]
    # overdue first, then today, upcoming, pending, completed last
    assert buckets == ["overdue", "today", "upcoming", "pending", "completed"]
    assert tasks[0]["overdue"] is True
    assert tasks[0]["title"] == "Overdue"
    assert tasks[-1]["completed"] is True

    c = tasks_section.counts(tasks)
    assert c == {"total": 5, "overdue": 1, "today": 1, "upcoming": 1, "pending": 1, "completed": 1}


def test_aggregates_across_providers(app, make_user, monkeypatch):
    from datetime import timezone
    _connect(monkeypatch, {"tasks", "microsoft_todo"})

    def fake(user, name, params):
        if name == "tasks_list_tasks":
            return {"tasks": [{"id": "g", "title": "G task", "status": "needsAction", "due": None}]}
        if name == "microsoft_todo_list_tasks":
            return {"tasks": [{"id": "m", "title": "M task", "is_completed": False,
                               "status": "notStarted", "due": None}]}
        return {"tasks": []}
    monkeypatch.setattr(tasks_section.tool_registry, "run_read", fake)

    tasks = tasks_section.build(make_user(), timezone.utc, TARGET)
    providers = {t["provider"] for t in tasks}
    assert providers == {"google", "microsoft"}


def test_one_provider_failing_does_not_sink_the_other(app, make_user, monkeypatch):
    from datetime import timezone
    _connect(monkeypatch, {"tasks", "microsoft_todo"})

    def fake(user, name, params):
        if name == "tasks_list_tasks":
            raise RuntimeError("google is down")
        if name == "microsoft_todo_list_tasks":
            return {"tasks": [{"id": "m", "title": "M task", "is_completed": False, "due": None}]}
        return {"tasks": []}
    monkeypatch.setattr(tasks_section.tool_registry, "run_read", fake)

    tasks = tasks_section.build(make_user(), timezone.utc, TARGET)
    assert [t["title"] for t in tasks] == ["M task"]  # google failure skipped, ms survived


def test_completed_tail_is_capped(app, make_user, monkeypatch):
    from datetime import timezone
    _connect(monkeypatch, {"tasks"})
    done = [{"id": f"d{i}", "title": f"done{i}", "status": "completed",
             "due": f"2026-07-0{i}T00:00:00Z"} for i in range(1, 9)]
    _google_returns(monkeypatch, done)
    tasks = tasks_section.build(make_user(), timezone.utc, TARGET)
    completed = [t for t in tasks if t["completed"]]
    assert len(completed) == tasks_section._MAX_COMPLETED  # capped, not all 8
