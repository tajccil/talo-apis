"""Write helpers + read query for the product-facing activity feed
(US-E5-API-1). See `app/models/activity_log.py`'s docstring for why this is
a separate concern from `app/integrations/core/audit_service.py`/`AuditLog`.

Two narrow write paths, both best-effort (a logging failure must never break
the actual write/transition that triggered it — same discipline every other
best-effort side-channel in this codebase already follows, e.g.
`audit_service.record`, `freshness_service`):

- `record_write`: called once, from the single choke point every approved
  chat/automation write already funnels through
  (`BaseConnector.execute_approved_action`). A no-op for any
  ``(connector_key, action)`` not in `_ACTIVITY_MAP` -- which is every read
  and every action not explicitly listed, so "don't log reads" is structural
  rather than something to remember at each call site.
- `record_suggestion_outcome`: called from `suggestion_service.accept`/
  `complete` only -- never `view`/`dismiss`/`snooze`/`expire`/`archive`,
  since those aren't outcomes a user would read as "TALO did this."
"""
from __future__ import annotations

import logging

from app.models.activity_log import ActivityLog

log = logging.getLogger(__name__)

# (connector_key, action) -> (activity_type, human title). Anything not
# listed here is a no-op -- e.g. every Gmail/calendar/contacts READ action,
# and any WRITE action not explicitly recognised as user-facing activity
# (Gmail has no write capabilities at all; Outlook Mail's send_message is
# intentionally not included -- out of scope per Epic E5's explicit
# enumeration of calendar/attendee/task/contact/suggestion actions only).
_ACTIVITY_MAP: dict[tuple[str, str], tuple[str, str]] = {
    ("calendar", "create_event"): ("calendar_event_created", "Calendar event created"),
    ("calendar", "update_event"): ("calendar_event_updated", "Calendar event updated"),
    ("calendar", "cancel_event"): ("calendar_event_deleted", "Calendar event deleted"),
    ("outlook_calendar", "create_event"): ("calendar_event_created", "Calendar event created"),
    ("outlook_calendar", "create_meeting"): ("calendar_event_created", "Meeting created"),
    ("outlook_calendar", "update_event"): ("calendar_event_updated", "Calendar event updated"),
    ("outlook_calendar", "cancel_event"): ("calendar_event_deleted", "Calendar event deleted"),
    ("meet", "create_meeting"): ("calendar_event_created", "Meeting created"),
    ("tasks", "create_task"): ("task_created", "Task created"),
    ("tasks", "update_task"): ("task_updated", "Task updated"),
    ("tasks", "complete_task"): ("task_completed", "Task completed"),
    ("tasks", "delete_task"): ("task_deleted", "Task deleted"),
    ("microsoft_todo", "create_task"): ("task_created", "Task created"),
    ("microsoft_todo", "update_task"): ("task_updated", "Task updated"),
    ("microsoft_todo", "complete_task"): ("task_completed", "Task completed"),
    ("microsoft_todo", "delete_task"): ("task_deleted", "Task deleted"),
    ("contacts", "create_contact"): ("contact_created", "Contact created"),
    ("contacts", "update_contact"): ("contact_updated", "Contact updated"),
    ("contacts", "delete_contact"): ("contact_deleted", "Contact deleted"),
    ("outlook_contacts", "create_contact"): ("contact_created", "Contact created"),
}

# Fields, in preference order, that plausibly hold a human-readable name for
# whatever was just written -- checked generically rather than importing each
# connector's own result shape, since every connector already returns one of
# these on a successful write (confirmed: calendar/tasks return "title",
# contacts return "name"/"display_name").
_DESCRIBE_KEYS = ("title", "name", "display_name", "summary")


def _describe(result: dict) -> str | None:
    if not isinstance(result, dict):
        return None
    for key in _DESCRIBE_KEYS:
        value = result.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def record_write(user, connector_key: str, action: str, result: dict) -> None:
    """Record one activity entry for a just-completed, approved write, or do
    nothing if ``(connector_key, action)`` isn't on the explicit loggable
    list. Never raises."""
    mapping = _ACTIVITY_MAP.get((connector_key, action))
    if mapping is None:
        return
    activity_type, title = mapping
    try:
        ActivityLog(
            user_id=str(user.id),
            activity_type=activity_type,
            title=title,
            description=_describe(result),
            source="chat",
        ).save()
    except Exception:  # noqa: BLE001 — logging must never break the write
        log.warning("activity_log: failed to record %s.%s", connector_key, action, exc_info=True)


def record_suggestion_outcome(user, suggestion, activity_type: str) -> None:
    """Record a suggestion accept/complete outcome, linked back to it via
    ``suggestion_id``. Never raises."""
    title = "Suggestion accepted" if activity_type == "suggestion_accepted" else "Suggestion completed"
    try:
        ActivityLog(
            user_id=str(user.id),
            activity_type=activity_type,
            title=title,
            description=suggestion.title,
            suggestion_id=str(suggestion.id),
            source="suggestion_engine",
        ).save()
    except Exception:  # noqa: BLE001 — logging must never break the transition
        log.warning("activity_log: failed to record %s for suggestion %s",
                    activity_type, getattr(suggestion, "id", "?"), exc_info=True)


def list_activity(user, limit: int = 50) -> list[ActivityLog]:
    """This user's activity, newest first."""
    return list(ActivityLog.objects(user_id=str(user.id)).order_by("-created_at").limit(limit))
