"""Product-facing activity feed of approved writes and suggestion outcomes
(US-E5-API-1, Epic E5 — Trust and Activity Log).

Deliberately **not** `app.models.audit_log.AuditLog`: `AuditLog` is an
internal compliance trail of every connector call (reads, previews, and
executes alike, redacted JSON blobs) written by
`app/integrations/core/audit_service.py` for security-audit purposes. This
model is a narrower, user-facing history — only the things a user would
recognise as "TALO did X for me": a completed, approved write, or a
suggestion transitioning to accepted/completed. The two logs coexist and are
written independently by separate call sites (see
`app/services/activity_log_service.py`); this model must never be merged
into, extended from, or written by anything in `audit_log.py`/
`audit_service.py`, and vice versa.

Append-only: unlike `FamilyMember`/`Profile`, nothing ever mutates an entry
after creation, so there's no soft-delete/`deleted_at` field — only the GDPR
erasure flow (already wired to pick this model up automatically, see
`app/services/erasure_service.py`'s `_OPTIONAL_COLLECTIONS`) ever removes a
row, and that's a genuine hard delete.
"""
from __future__ import annotations

from mongoengine import DateTimeField, Document, StringField

from app.models.types import utcnow


class ActivityLog(Document):
    meta = {
        "collection": "activity_logs",
        "indexes": ["user_id", "-created_at"],
    }

    user_id = StringField(required=True)
    # e.g. "calendar_event_created", "task_completed", "suggestion_accepted"
    # -- see activity_log_service.py's mapping for the full set. Not
    # `required` at the schema level (the erasure regression test constructs
    # a bare `ActivityLog(user_id=...)`) -- the application-level guarantee
    # is activity_log_service's own write helpers, whose function signatures
    # require both.
    activity_type = StringField(max_length=50)
    title = StringField(max_length=255)
    description = StringField()
    # Links back to the Suggestion this outcome came from; null for a plain
    # approved write that didn't originate from a suggestion.
    suggestion_id = StringField(null=True)
    # e.g. "chat", "suggestion_engine".
    source = StringField(max_length=50)
    created_at = DateTimeField(default=utcnow)

    def to_public_dict(self) -> dict:
        return {
            "id": str(self.id),
            "activity_type": self.activity_type,
            "title": self.title,
            "description": self.description,
            "suggestion_id": self.suggestion_id,
            "source": self.source,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
