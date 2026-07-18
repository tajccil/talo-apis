"""Tasks section of the full Daily Brief.

Aggregates the user's to-do items across every connected task provider
(Google Tasks + Microsoft To Do), mirroring the calendar aggregator's resilient
design: one provider failing never sinks the others, and no connected task
provider degrades to an empty list — never an error.

Each task is bucketed relative to the brief's target day (overdue / today /
upcoming / pending / completed) and returned OVERDUE-FIRST, which is the order
the spec asks the home screen to surface. Completed tasks are capped (a finished
list can be long) so the brief stays a brief; live counts are exposed via
:func:`counts` for the summary/greeting to reason over.
"""
from __future__ import annotations

import logging
from datetime import date

from app.automation import tool_registry
from app.integrations.core import permission_policy as pp
from app.travel import travel_planner  # _parse_dt: tolerant ISO / bare-date parser

log = logging.getLogger(__name__)

_GOOGLE_TOOL = "tasks_list_tasks"
_MS_TOOL = "microsoft_todo_list_tasks"

# Bucket render order (overdue first) and per-response caps.
_BUCKET_ORDER = {"overdue": 0, "today": 1, "upcoming": 2, "pending": 3, "completed": 4}
_MAX_TASKS = 50          # overall guard against a very large task list
_MAX_COMPLETED = 5       # a brief shows a few "done today", not the whole archive


def _due_date(due, tz) -> date | None:
    dt = travel_planner._parse_dt(due)
    return dt.astimezone(tz).date() if dt is not None else None


def _bucket(due_date: date | None, completed: bool, target: date) -> str:
    if completed:
        return "completed"
    if due_date is None:
        return "pending"        # actionable but undated
    if due_date < target:
        return "overdue"
    if due_date == target:
        return "today"
    return "upcoming"


def _normalize(raw_task: dict, provider: str, tz, target: date) -> dict:
    status = (raw_task.get("status") or "").strip().lower()
    completed = bool(raw_task.get("is_completed") or status == "completed")
    due = raw_task.get("due")
    bucket = _bucket(_due_date(due, tz), completed, target)
    return {
        "id": raw_task.get("id"),
        "title": raw_task.get("title"),
        "due": due,
        "status": "completed" if completed else (status or "needsAction"),
        "completed": completed,
        "overdue": bucket == "overdue",
        "bucket": bucket,
        "provider": provider,
    }


def _google_tasks(user) -> list[tuple[dict, str]]:
    res = tool_registry.run_read(user, _GOOGLE_TOOL, {"show_completed": True})
    return [(t, "google") for t in (res.get("tasks") or [])]


def _ms_tasks(user) -> list[tuple[dict, str]]:
    # The Microsoft To Do connector resolves the account + default list itself.
    res = tool_registry.run_read(user, _MS_TOOL, {"max_results": 50})
    return [(t, "microsoft") for t in (res.get("tasks") or [])]


def _sources_for(user) -> list:
    sources = []
    if pp.has_service(user, "tasks"):
        sources.append(_google_tasks)
    if pp.has_service(user, "microsoft_todo"):
        sources.append(_ms_tasks)
    return sources


def build(user, tz, target: date) -> list[dict]:
    """Merged, bucketed, overdue-first task list for ``target``. Empty (never an
    error) when no task provider is connected or every source fails."""
    collected: list[dict] = []
    for source in _sources_for(user):
        try:
            for raw, provider in source(user):
                collected.append(_normalize(raw, provider, tz, target))
        except Exception as exc:  # noqa: BLE001 — one provider must not sink the rest
            log.warning("brief.tasks: source %s failed (%s)", getattr(source, "__name__", "?"),
                        type(exc).__name__)

    # Trim the completed tail before ordering so the cap keeps the freshest done
    # items (they sort last anyway); keep every actionable task.
    completed = [t for t in collected if t["completed"]]
    actionable = [t for t in collected if not t["completed"]]
    completed.sort(key=lambda t: t.get("due") or "", reverse=True)
    trimmed = actionable + completed[:_MAX_COMPLETED]

    trimmed.sort(key=lambda t: (_BUCKET_ORDER.get(t["bucket"], 9), t.get("due") or "~"))
    return trimmed[:_MAX_TASKS]


def counts(tasks: list[dict]) -> dict:
    out = {"total": len(tasks), "overdue": 0, "today": 0,
           "upcoming": 0, "pending": 0, "completed": 0}
    for t in tasks:
        out[t.get("bucket", "pending")] = out.get(t.get("bucket", "pending"), 0) + 1
    return out
