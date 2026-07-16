"""Non-personal audit record of an account/household erasure (US-E2-API-3, CAT 12).

Deliberately a SEPARATE collection from :class:`app.models.audit_log.AuditLog`,
whose ``user_id`` is a required raw identifier — this record must contain **no
PII**. The user is recorded only as a salted SHA-256 hash, so the row proves an
erasure happened (and when, and how much was removed) without re-identifying the
person whose data was erased.
"""
from __future__ import annotations

from mongoengine import DateTimeField, DictField, Document, StringField

from app.models.types import utcnow

EVENT_ACCOUNT_ERASED = "account_erased"


class ErasureAudit(Document):
    meta = {
        "collection": "erasure_audits",
        "indexes": ["-erased_at", "hashed_user_id"],
    }

    event = StringField(required=True, default=EVENT_ACCOUNT_ERASED, max_length=50)
    # Salted SHA-256 of the user id — one-way, non-reversible, non-PII.
    hashed_user_id = StringField(required=True, max_length=64)
    # Per-collection counts of rows removed (e.g. {"profiles": 1, "family_members": 3}).
    deleted_counts = DictField(default=dict)
    erased_at = DateTimeField(default=utcnow)

    def to_public_dict(self) -> dict:
        return {
            "event": self.event,
            "hashed_user_id": self.hashed_user_id,
            "deleted_counts": dict(self.deleted_counts or {}),
            "erased_at": self.erased_at.isoformat() if self.erased_at else None,
        }
