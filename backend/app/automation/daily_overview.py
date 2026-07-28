"""Merge calendar events (Google + Microsoft) and tasks (Google Tasks +
Microsoft To Do) into one exhaustive, time-ordered "what do I have today"
answer.

A distinct module (not calendar_flow.py/collect_service.py) because this
merges two DIFFERENT tool families across up to four independent connectors,
unlike collect_service.py's own both-providers merge (_run_both_providers),
which only ever merges the SAME tool across two accounts of one provider pair.
Reminders are already plain calendar events under the hood
(intent="create_reminder", tool="calendar_create_event") and recurring events
are already plain events too -- neither needs special handling here. There is
no holiday integration in this codebase.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from datetime import timezone as _timezone

from app.automation import slot_filler, tool_registry
from app.integrations.core import permission_policy as pp

_OVERVIEW_CUES = (
    "what do i have", "what do we have", "what's my day", "whats my day",
    "how does my day look", "how's my day looking", "hows my day looking",
    "anything today", "what's happening today", "whats happening today",
    "what's on today", "whats on today",
)
# A message naming ONE domain explicitly keeps going to that narrower,
# existing intent (calendar-only, tasks-only, contacts, or mail), not the
# merged day overview.
_CALENDAR_SCOPE = ("calendar", "schedule", "agenda", "meetings", "events")
_TASK_SCOPE = ("task", "tasks", "to-do", "to do", "todo", "todos",
               "on my table", "on the table", "on my plate", "on the plate")
_CONTACTS_SCOPE = ("contact", "contacts", "address book", "phone", "mobile", "cell")
_MAIL_SCOPE = ("email", "emails", "e-mail", "e-mails", "mail", "mails", "inbox",
               "gmail", "unread", "draft", "drafts")


def is_overview_request(message: str) -> bool:
    """True for a broad daily-overview question ("what do I have today",
    "what do I have on the 25th", "what's happening next Friday") -- narrower
    than calendar_flow.classify_calendar_intent's own bare match on the same
    phrase, which still wins whenever the message names ONE domain explicitly
    ("what's on my calendar today", "what tasks do I have", "what contacts do
    I have"). Any date the message names is resolved by :func:`resolve_overview_date`."""
    low = (message or "").lower()
    if not any(c in low for c in _OVERVIEW_CUES):
        return False
    if (any(w in low for w in _CALENDAR_SCOPE) or any(w in low for w in _TASK_SCOPE)
            or any(w in low for w in _CONTACTS_SCOPE) or any(w in low for w in _MAIL_SCOPE)):
        return False
    return True


def resolve_overview_date(message: str, now: datetime) -> date:
    """The day the overview is about -- whatever date the message names
    (tomorrow / the 25th / next Friday / 2026-07-25), else today."""
    iso = slot_filler.resolve_date(message, now)
    if iso:
        try:
            return date.fromisoformat(iso)
        except ValueError:
            pass
    return now.date()


def _day_window(target: date, now: datetime) -> tuple[str, str]:
    tz = now.tzinfo or _timezone.utc
    start = datetime(target.year, target.month, target.day, 0, 0, tzinfo=tz)
    end = start + timedelta(days=1)
    return start.isoformat(), end.isoformat()


def _parse_dt(raw: str | None, now: datetime) -> datetime:
    """Best-effort ISO8601 parse, always returned in the same
    naive-vs-aware "shape" as ``now`` so every collected item can be sorted
    together without Python's aware/naive comparison error."""
    if not raw:
        return now
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return now
    if parsed.tzinfo is None and now.tzinfo is not None:
        parsed = parsed.replace(tzinfo=now.tzinfo)
    elif parsed.tzinfo is not None and now.tzinfo is None:
        parsed = parsed.replace(tzinfo=None)
    return parsed


def _event_title_and_when(event: dict) -> tuple[str, str]:
    """Google's and Outlook's calendar connectors normalize an event to two
    DIFFERENT shapes (``summary``/``start: {dateTime|date}`` vs ``title``/
    ``start_time``) -- read whichever fields the connector that produced this
    event actually filled in."""
    title = event.get("summary") or event.get("title") or "(untitled)"
    start = event.get("start")
    if isinstance(start, dict):
        raw = start.get("dateTime") or start.get("date") or ""
    else:
        raw = event.get("start_time") or ""
    return title, raw


def _calendar_lines(user, now: datetime, target: date) -> list[tuple[datetime, str]]:
    time_min, time_max = _day_window(target, now)
    payload = {"time_min": time_min, "time_max": time_max, "max_results": 25}
    lines = []
    for service, tool in (
        ("calendar", "calendar_list_events"),
        ("outlook_calendar", "outlook_calendar_list_events"),
    ):
        if not pp.has_service(user, service):
            continue
        try:
            result = tool_registry.run_read(user, tool, payload)
        except Exception:  # noqa: BLE001 -- one dead provider must not sink the answer
            continue
        for e in (result or {}).get("events") or []:
            title, raw_when = _event_title_and_when(e)
            label = raw_when[11:16] if "T" in raw_when else "All day"
            lines.append((_parse_dt(raw_when, now), f"{label} — {title}"))
    return lines


def _task_lines(user, now: datetime, target: date) -> list[tuple[datetime, str]]:
    """Only incomplete tasks due on or before the target day -- an undated
    backlog task isn't "for that day" and would otherwise dominate the overview."""
    today = target.isoformat()
    lines = []
    for service, tool in (("tasks", "tasks_list_tasks"), ("microsoft_todo", "microsoft_todo_list_tasks")):
        if not pp.has_service(user, service):
            continue
        try:
            result = tool_registry.run_read(user, tool, {})
        except Exception:  # noqa: BLE001
            continue
        for t in (result or {}).get("tasks") or []:
            status = (t.get("status") or "").lower()
            if status == "completed" or t.get("is_completed"):
                continue
            due = (t.get("due") or "")[:10]
            # Only a task actually due today or earlier counts as "today" --
            # an undated backlog task, or one due in the future, is excluded.
            if not due or due > today:
                continue
            sort_dt = now if not due else _parse_dt(due + "T00:00:00", now)
            lines.append((sort_dt, f"Task — {t.get('title') or '(untitled)'}"))
    return lines


def build_answer(user, now: datetime, target: date | None = None) -> str:
    """Every calendar event and every incomplete, due-on-or-before-target task
    for ``target`` (default today), merged into one time-ordered list -- never a
    truncated summary."""
    if target is None:
        target = now.date()
    when = "today" if target == now.date() else f"{target.strftime('%A')}, {target.day} {target.strftime('%B')}"
    items = _calendar_lines(user, now, target) + _task_lines(user, now, target)
    if not items:
        return f"You have nothing on your calendar or task list {when}."
    items.sort(key=lambda it: it[0])
    return f"Here's everything you have {when}:\n" + "\n".join(f"- {text}" for _, text in items)
