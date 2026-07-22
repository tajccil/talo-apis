"""Resolve "set reminder" against the conversation's active actionable object.

A bare reminder ("set reminder for 5pm", "remind me at 5") is NOT automatically
a new calendar event. Resolution order:

1. Active task (just created / selected) → set that task's due time
2. Active calendar event → calendar reminder / create_reminder
3. Both active → ask which domain
4. Neither, or a new subject ("remind me to call mom") → calendar create_reminder

Deterministic; never raises.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from app.automation import calendar_flow, event_resolution, slot_filler

CLARIFY_REMINDER = "clarify_reminder_target"
TASK_REMINDER = "task_reminder"
CLARIFY_REMINDER_MESSAGE = (
    "Is this reminder for your recent task, or should I put it on your calendar?"
)

# Includes common misspellings so "set remainder for 5pm" still resolves.
_REMINDER_LIKE_RE = re.compile(
    r"\b(remind(?:\s+me)?|reminders?|remainders?)\b",
    re.I,
)
# A NEW reminder subject ("remind me to buy milk") — not a bind-to-active-object cue.
_NEW_SUBJECT_RE = re.compile(
    r"\bremind(?:\s+me)?\s+(?:to|about|that)\s+\S"
    r"|\breminder\s+(?:to|about|that)\s+\S"
    r"|\bremainder\s+(?:to|about|that)\s+\S",
    re.I,
)


def is_reminder_like(message: str) -> bool:
    return bool(_REMINDER_LIKE_RE.search(message or ""))


def has_new_reminder_subject(message: str) -> bool:
    return bool(_NEW_SUBJECT_RE.search(message or ""))


def active_task(calendar_context: dict | None) -> dict | None:
    ctx = calendar_context if isinstance(calendar_context, dict) else {}
    for key in ("last_created_task", "last_selected_task"):
        task = ctx.get(key)
        if isinstance(task, dict) and task.get("id"):
            return task
    return None


def resolve(message: str, calendar_context: dict | None = None) -> str | None:
    """Tool/intent for a reminder-shaped message, or ``None`` if not reminder-like.

    Returns ``TASK_REMINDER``, ``create_reminder``, ``CLARIFY_REMINDER``, or
    ``None`` (not a reminder ask).
    """
    if not is_reminder_like(message):
        return None
    # Keep calendar_flow's existing "remind me to …" create path for new subjects.
    if has_new_reminder_subject(message):
        return "create_reminder"

    task = active_task(calendar_context)
    event = event_resolution.single_referenced_event(calendar_context or {})
    if task and event:
        return CLARIFY_REMINDER
    if task:
        return TASK_REMINDER
    if event:
        return "create_reminder"
    # No active object — still a reminder (calendar), including typo "remainder".
    return "create_reminder"


def due_iso_from_message(message: str, now: datetime) -> str | None:
    """RFC3339 due timestamp for a task reminder from the message's date/time."""
    date_iso = slot_filler.resolve_date(message, now) or now.date().isoformat()
    times = slot_filler.find_times(message)
    if not times:
        window = slot_filler.hour_range(message)
        if window:
            times = [window[0]]
    if not times:
        # Bare "at 5" / "for 5pm" already covered by find_times; try daytime hour.
        m = re.search(r"\b(?:at|for|by)\s+(\d{1,2})(?!\d)\b", message or "", re.I)
        if m:
            h = slot_filler._daytime_hour(int(m.group(1)))
            times = [f"{h:02d}:00"]
    if not times:
        return None
    hh, mm = times[0].split(":")
    # Google Tasks due is date-only in practice for many clients, but RFC3339
    # with time is accepted and surfaces as the due moment.
    try:
        due = datetime.fromisoformat(f"{date_iso}T{int(hh):02d}:{int(mm):02d}:00")
    except ValueError:
        return None
    if now.tzinfo is not None and due.tzinfo is None:
        due = due.replace(tzinfo=now.tzinfo)
    return due.isoformat()
