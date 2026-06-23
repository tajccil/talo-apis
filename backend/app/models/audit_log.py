"""Immutable audit trail of every connector action and confirmation decision.

Summaries are stored already-redacted by the audit service (no tokens, no
secrets, no raw email bodies).
"""
from __future__ import annotations

import uuid

from app.extensions import db
from app.models.types import GUID, utcnow


class AuditLog(db.Model):
    __tablename__ = "audit_logs"

    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    user_id = db.Column(GUID(), db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    action_name = db.Column(db.String(120), nullable=False)
    connector = db.Column(db.String(50), nullable=False)
    request_summary = db.Column(db.Text)
    result_summary = db.Column(db.Text)
    confirmation_required = db.Column(db.Boolean, nullable=False, default=False)
    confirmed_by_user = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False, index=True)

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
