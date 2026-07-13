"""A user's OAuth connection to an external provider (Google for now).

One document per (user, provider, provider_account_id). With Google incremental
authorization, the single refresh token accumulates scopes over time, so
per-service "connected" status is derived from `granted_scopes`.

The refresh token is stored ENCRYPTED in `encrypted_refresh_token` and is
never returned through any API response.
"""
from __future__ import annotations

from mongoengine import DateTimeField, Document, IntField, ListField, StringField

from app.models.types import utcnow

CONNECTION_ACTIVE = "active"
CONNECTION_EXPIRED = "expired"
CONNECTION_REVOKED = "revoked"


class ConnectedAccount(Document):
    meta = {
        "collection": "connected_accounts",
        "indexes": [
            "user_id",
            {"fields": ["user_id", "provider", "provider_account_id"], "unique": True},
        ],
    }

    user_id = StringField(required=True)
    provider = StringField(required=True, default="google", max_length=50)
    provider_account_id = StringField(required=True, max_length=255)
    granted_scopes = ListField(StringField(), default=list)
    connection_status = StringField(required=True, default=CONNECTION_ACTIVE, max_length=20)
    encrypted_refresh_token = StringField()
    # The live access token, persisted (encrypted) in Mongo rather than an
    # in-process cache -- Mongo, not any one gunicorn worker's memory, is the
    # source of truth so every worker agrees on which token is current. See
    # app/integrations/core/token_service.py.
    encrypted_access_token = StringField()
    token_expiry = DateTimeField()
    # Bumped on every successful refresh; lets callers detect a stale read
    # (e.g. one taken before another worker's concurrent refresh landed).
    token_version = IntField(default=0)
    created_at = DateTimeField(default=utcnow)
    updated_at = DateTimeField(default=utcnow)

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
