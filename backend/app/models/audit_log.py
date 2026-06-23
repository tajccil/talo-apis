"""Immutable audit trail of every connector action and confirmation decision.

Summaries are stored already-redacted by the audit service (no tokens, no
secrets, no raw email bodies).
"""
from __future__ import annotations

from mongoengine import BooleanField, DateTimeField, Document, StringField

from app.models.types import utcnow


class AuditLog(Document):
    meta = {
        "collection": "audit_logs",
        "indexes": ["user_id", "-created_at"],
    }

    user_id = StringField(required=True)
    action_name = StringField(required=True, max_length=120)
    connector = StringField(required=True, max_length=50)
    request_summary = StringField()
    result_summary = StringField()
    confirmation_required = BooleanField(required=True, default=False)
    confirmed_by_user = BooleanField(required=True, default=False)
    created_at = DateTimeField(default=utcnow)

    def to_public_dict(self) -> dict:
        return {
            "id": str(self.id),
            "action_name": self.action_name,
            "connector": self.connector,
            "request_summary": self.request_summary,
            "result_summary": self.result_summary,
            "confirmation_required": self.confirmation_required,
            "confirmed_by_user": self.confirmed_by_user,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
