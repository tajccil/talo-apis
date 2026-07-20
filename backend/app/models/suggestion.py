"""A proactive suggestion surfaced to the user (Epic E4 — Generic Suggestion
Engine). One shared lifecycle for every suggestion category (calendar,
travel, gift, tasks, term-date, ...) rather than a bespoke state machine per
category — that's the "generic" in the epic name.

Rule plugins (``app/automation/suggestion_rules/``) produce unsaved
candidates; the suggestion engine (``app/automation/suggestion_engine.py``)
picks a winner and saves it here with ``status="generated"``. The lifecycle
API (``app/api/suggestions.py``) then transitions it through
view/accept/dismiss/snooze as the user interacts with it.
"""
from __future__ import annotations

from mongoengine import DateTimeField, DictField, Document, IntField, StringField

from app.models.types import utcnow

STATUS_GENERATED = "generated"
STATUS_DISPLAYED = "displayed"
STATUS_VIEWED = "viewed"
STATUS_ACCEPTED = "accepted"
STATUS_DISMISSED = "dismissed"
STATUS_SNOOZED = "snoozed"
STATUS_COMPLETED = "completed"
STATUS_EXPIRED = "expired"

ALL_STATUSES = (
    STATUS_GENERATED, STATUS_DISPLAYED, STATUS_VIEWED, STATUS_ACCEPTED,
    STATUS_DISMISSED, STATUS_SNOOZED, STATUS_COMPLETED, STATUS_EXPIRED,
)

# Statuses a suggestion is still "live" in -- eligible to be shown/acted on.
# Used by the lifecycle API's default listing and by anything that wants to
# know "is there still an open suggestion" without hardcoding the status list.
ACTIVE_STATUSES = (STATUS_GENERATED, STATUS_DISPLAYED, STATUS_VIEWED, STATUS_SNOOZED)

# Valid status transitions -- anything not listed here is rejected with a
# clear error rather than a silent no-op (US-E4-API-1 AC: "a status
# transition that doesn't make sense ... then reject with a clear error").
_ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    STATUS_GENERATED: {STATUS_DISPLAYED, STATUS_VIEWED, STATUS_ACCEPTED, STATUS_DISMISSED, STATUS_SNOOZED, STATUS_EXPIRED},
    STATUS_DISPLAYED: {STATUS_VIEWED, STATUS_ACCEPTED, STATUS_DISMISSED, STATUS_SNOOZED, STATUS_EXPIRED},
    STATUS_VIEWED: {STATUS_ACCEPTED, STATUS_DISMISSED, STATUS_SNOOZED, STATUS_EXPIRED},
    STATUS_SNOOZED: {STATUS_DISPLAYED, STATUS_VIEWED, STATUS_ACCEPTED, STATUS_DISMISSED, STATUS_EXPIRED},
    STATUS_ACCEPTED: {STATUS_COMPLETED},
    # Terminal -- nothing transitions out of these (e.g. can't dismiss an
    # already-completed suggestion).
    STATUS_DISMISSED: set(),
    STATUS_COMPLETED: set(),
    STATUS_EXPIRED: set(),
}


class InvalidTransition(Exception):
    """A status transition that isn't valid from the suggestion's current
    status (e.g. dismissing an already-completed suggestion)."""


class Suggestion(Document):
    meta = {
        "collection": "suggestions",
        "indexes": [
            "user_id",
            {"fields": ["user_id", "status"]},
            {"fields": ["user_id", "status", "snoozed_until"]},
        ],
    }

    user_id = StringField(required=True)
    # The rule plugin's name (Suggestion.source == SuggestionRule.name), e.g.
    # "calendar_schedule", "gift_reminder" -- attributes a suggestion back to
    # the rule that produced it. Not `required` at the schema level (the
    # erasure regression test constructs a bare `Suggestion(user_id=...)`) --
    # the application-level guarantee is `suggestion_service.save_generated`,
    # whose own function signature requires both.
    source = StringField(max_length=100)
    title = StringField(max_length=255)
    short_message = StringField(max_length=500)
    # Filled in by AI ranking (US-E4-API-4); null until then, and null forever
    # when AI ranking degrades to the placeholder fallback.
    reason = StringField(max_length=500)
    priority = IntField(default=0)
    status = StringField(choices=ALL_STATUSES, default=STATUS_GENERATED)
    snoozed_until = DateTimeField()
    # Source-specific payload (event id, task id, family_member id, ...) --
    # opaque to the lifecycle API, read only by the originating rule/native UI.
    metadata = DictField()

    # Orthogonal to `status` -- "archive" hides a suggestion from the default
    # list view without pretending it reached some terminal lifecycle state
    # (mirrors the `deleted_at` soft-delete convention used elsewhere, e.g.
    # app/models/family_member.py, rather than adding a status value for it).
    archived_at = DateTimeField()

    created_at = DateTimeField(default=utcnow)
    updated_at = DateTimeField(default=utcnow)

    def transition(self, new_status: str) -> None:
        """Move to ``new_status`` if valid from the current status; raise
        ``InvalidTransition`` otherwise -- never a silent no-op."""
        if new_status not in ALL_STATUSES:
            raise InvalidTransition(f"'{new_status}' is not a valid suggestion status.")
        allowed = _ALLOWED_TRANSITIONS.get(self.status, set())
        if new_status not in allowed:
            raise InvalidTransition(
                f"Cannot move a suggestion from '{self.status}' to '{new_status}'."
            )
        self.status = new_status
        self.updated_at = utcnow()

    def archive(self) -> None:
        self.archived_at = utcnow()
        self.updated_at = utcnow()

    def to_public_dict(self) -> dict:
        return {
            "id": str(self.id),
            "source": self.source,
            "title": self.title,
            "short_message": self.short_message,
            "reason": self.reason,
            "priority": self.priority,
            "status": self.status,
            "snoozed_until": self.snoozed_until.isoformat() if self.snoozed_until else None,
            "metadata": self.metadata or {},
            "archived": self.archived_at is not None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
