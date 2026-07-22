"""Suggestion lifecycle (US-E4-API-1).

Every operation is scoped to the owning user (``str(user.id)``) — a
suggestion is fetched by ``(id, user_id)`` so one user can never read or act
on another's. Status transitions go through ``Suggestion.transition()``
(``InvalidTransition`` on a nonsensical move, e.g. dismissing an already-
completed suggestion) rather than being hand-rolled per route.
"""
from __future__ import annotations

from datetime import datetime, timezone

from mongoengine.errors import ValidationError

from app.models.suggestion import (
    STATUS_ACCEPTED,
    STATUS_COMPLETED,
    STATUS_DISMISSED,
    STATUS_DISPLAYED,
    STATUS_EXPIRED,
    STATUS_SNOOZED,
    STATUS_VIEWED,
    InvalidTransition,
    Suggestion,
)
from app.models.types import utcnow
from app.services import activity_log_service


def get_suggestion(user, suggestion_id) -> Suggestion | None:
    """Owned suggestion, or ``None`` (also for a malformed id)."""
    try:
        return Suggestion.objects(id=suggestion_id, user_id=str(user.id)).first()
    except ValidationError:
        return None


def resurface_due_snoozed(user) -> int:
    """Flip any ``snoozed`` suggestion whose ``snoozed_until`` has passed back
    to ``displayed`` so it's eligible to surface again -- the contract
    ``US-E4-API-1`` documents for whatever consumes suggestions ("query
    status=snoozed AND snoozed_until<=now() as eligible-to-resurface").
    Returns the number resurfaced."""
    due = Suggestion.objects(
        user_id=str(user.id), status=STATUS_SNOOZED, snoozed_until__lte=utcnow(),
    )
    count = due.count()
    if count:
        due.update(status=STATUS_DISPLAYED, updated_at=utcnow())
    return count


def list_suggestions(user, status: str | None = None, include_archived: bool = False) -> list[Suggestion]:
    """This user's suggestions, newest first. Resurfaces due-snoozed
    suggestions first so the caller never sees a stale ``snoozed`` status past
    its ``snoozed_until``."""
    resurface_due_snoozed(user)
    query = {"user_id": str(user.id)}
    if status:
        query["status"] = status
    if not include_archived:
        query["archived_at"] = None
    return list(Suggestion.objects(**query).order_by("-created_at"))


def _transition(user, suggestion_id, new_status: str, **fields) -> tuple[Suggestion | None, str | None]:
    suggestion = get_suggestion(user, suggestion_id)
    if suggestion is None:
        return None, "not_found"
    try:
        suggestion.transition(new_status)
    except InvalidTransition as exc:
        return None, str(exc)
    for key, value in fields.items():
        setattr(suggestion, key, value)
    suggestion.save()
    return suggestion, None


def view(user, suggestion_id) -> tuple[Suggestion | None, str | None]:
    return _transition(user, suggestion_id, STATUS_VIEWED)


def accept(user, suggestion_id) -> tuple[Suggestion | None, str | None]:
    """Accept a suggestion -- an outcome (Epic E5), so it's also recorded to
    the user-facing activity log, linked by `suggestion_id`."""
    suggestion, error = _transition(user, suggestion_id, STATUS_ACCEPTED)
    if suggestion is not None:
        activity_log_service.record_suggestion_outcome(user, suggestion, "suggestion_accepted")
    return suggestion, error


def complete(user, suggestion_id) -> tuple[Suggestion | None, str | None]:
    """Mark an already-accepted suggestion as completed -- an outcome (Epic
    E5), so it's also recorded to the user-facing activity log."""
    suggestion, error = _transition(user, suggestion_id, STATUS_COMPLETED)
    if suggestion is not None:
        activity_log_service.record_suggestion_outcome(user, suggestion, "suggestion_completed")
    return suggestion, error


def dismiss(user, suggestion_id) -> tuple[Suggestion | None, str | None]:
    return _transition(user, suggestion_id, STATUS_DISMISSED)


def expire(user, suggestion_id) -> tuple[Suggestion | None, str | None]:
    return _transition(user, suggestion_id, STATUS_EXPIRED)


def snooze(user, suggestion_id, until) -> tuple[Suggestion | None, str | None]:
    """``until`` is an ISO-8601 datetime string (the lifecycle API's
    contract). Rejects a malformed or past value rather than silently
    snoozing forever/immediately-resurfacing."""
    if not isinstance(until, str) or not until.strip():
        return None, "'until' is required (ISO-8601 datetime)."
    try:
        parsed = datetime.fromisoformat(until.strip().replace("Z", "+00:00"))
    except ValueError:
        return None, "'until' must be an ISO-8601 datetime."
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    if parsed <= utcnow():
        return None, "'until' must be in the future."
    return _transition(user, suggestion_id, STATUS_SNOOZED, snoozed_until=parsed)


def archive(user, suggestion_id) -> tuple[Suggestion | None, str | None]:
    """Hide from the default list view -- orthogonal to `status` (works from
    any status, including terminal ones), same as a soft-delete elsewhere."""
    suggestion = get_suggestion(user, suggestion_id)
    if suggestion is None:
        return None, "not_found"
    suggestion.archive()
    suggestion.save()
    return suggestion, None
