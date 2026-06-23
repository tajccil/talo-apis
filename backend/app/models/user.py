"""Application user, identified by their Google subject id (never a password)."""
from __future__ import annotations

import uuid

from app.extensions import db
from app.models.types import GUID, utcnow


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    google_subject_id = db.Column(db.String(255), unique=True, nullable=False, index=True)
    email = db.Column(db.String(320), unique=True, nullable=False, index=True)
    display_name = db.Column(db.String(255))
    avatar_url = db.Column(db.Text)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    last_login_at = db.Column(db.DateTime(timezone=True))

    connected_accounts = db.relationship(
        "ConnectedAccount", backref="user", cascade="all, delete-orphan", lazy="selectin"
    )
    workflows = db.relationship(
        "AutomationWorkflow", backref="user", cascade="all, delete-orphan", lazy="selectin"
    )
    audit_logs = db.relationship(
        "AuditLog", backref="user", cascade="all, delete-orphan", lazy="selectin"
    )

    def to_public_dict(self) -> dict:
        return {
            "id": str(self.id),
            "email": self.email,
            "display_name": self.display_name,
            "avatar_url": self.avatar_url,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "last_login_at": self.last_login_at.isoformat() if self.last_login_at else None,
        }
