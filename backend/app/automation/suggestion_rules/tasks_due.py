"""Overdue task (US-E4-API-3).

Reads ``brief_context["tasks"]`` — already aggregated across Google Tasks +
Microsoft To Do and bucketed (``overdue``/``today``/``upcoming``/...) by
``app/brief/sections/tasks_section.py`` — rather than querying the tasks
connector a second time.
"""
from __future__ import annotations

from app.automation.suggestion_rules.base import SuggestionRule


class TasksDueRule(SuggestionRule):
    name = "tasks_due"

    def evaluate(self, user, brief_context: dict):
        overdue = [t for t in (brief_context.get("tasks") or []) if t.get("bucket") == "overdue"]
        if not overdue:
            return None
        first = overdue[0]
        title = (first.get("title") or "a task").strip()
        plural = "" if len(overdue) == 1 else f" (and {len(overdue) - 1} more)"
        return self.candidate(
            user, title="Overdue task",
            short_message=f"You have an overdue task: \"{title}\"{plural}.",
            priority=6,
            metadata={
                "task_ids": [t.get("id") for t in overdue],
                "phrase": "List my overdue tasks",
            },
        )
