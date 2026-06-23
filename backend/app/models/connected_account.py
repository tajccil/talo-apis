"""A user's OAuth connection to an external provider (Google for now).

One row per (user, provider, provider_account_id). With Google incremental
authorization, the single refresh token accumulates scopes over time, so
per-service "connected" status is derived from `granted_scopes`.

The refresh token is stored ENCRYPTED in `encrypted_refresh_token` and is
never returned through any API response.
"""
from __future__ import annotations

import uuid

from app.extensions import db
from app.models.types import GUID, utcnow

CONNECTION_ACTIVE = "active"
CONNECTION_EXPIRED = "expired"
CONNECTION_REVOKED = "revoked"


class ConnectedAccount(db.Model):
    __tablename__ = "connected_accounts"

    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    user_id = db.Column(GUID(), db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    provider = db.Column(db.String(50), nullable=False, default="google")
    provider_account_id = db.Column(db.String(255), nullable=False)
    granted_scopes = db.Column(db.JSON, nullable=False, default=list)
    connection_status = db.Column(db.String(20), nullable=False, default=CONNECTION_ACTIVE)
    encrypted_refresh_token = db.Column(db.Text)
    token_expiry = db.Column(db.DateTime(timezone=True))
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    __table_args__ = (
        db.UniqueConstraint("user_id", "provider", "provider_account_id", name="uq_user_provider_account"),
    )

    def has_scopes(self, required: list[str]) -> bool:
        granted = set(self.granted_scopes or [])
        return all(scope in granted for scope in required)

    def to_public_dict(self) -> dict:
        """Safe representation. NEVER includes the encrypted refresh token."""
        return {
            "id": str(self.id),
            "provider": self.provider,
            "provider_account_id": self.provider_account_id,
            "granted_scopes": list(self.granted_scopes or []),
            "connection_status": self.connection_status,
            "token_expiry": self.token_expiry.isoformat() if self.token_expiry else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
