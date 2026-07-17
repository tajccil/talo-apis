"""Application user.

Identity can come from any of: Google (``google_subject_id``), Microsoft
(``microsoft_subject_id``), Apple (``apple_subject_id``), or email + password
(``password_hash``). All are optional so a user may have one or several;
``email`` is the one always-present key. OAuth-only users have no
``password_hash``; password users have no provider subject id.

Each subject-id index is ``sparse``: users without that provider are absent from
the index entirely. A non-sparse unique index would collide across every
document sharing a null value, 401-ing the whole app.
"""
from __future__ import annotations

from mongoengine import DateTimeField, Document, IntField, StringField

from app.models.types import utcnow


class User(Document):
    meta = {
        "collection": "users",
        "indexes": [
            {"fields": ["google_subject_id"], "unique": True, "sparse": True},
            {"fields": ["microsoft_subject_id"], "unique": True, "sparse": True},
            {"fields": ["apple_subject_id"], "unique": True, "sparse": True},
            {"fields": ["email"], "unique": True},
        ],
    }

    # --- Identity (any subset may be set; email is always present) ---
    google_subject_id = StringField(unique=True, sparse=True, max_length=255)
    microsoft_subject_id = StringField(unique=True, sparse=True, max_length=255)
    apple_subject_id = StringField(unique=True, sparse=True, max_length=255)
    email = StringField(required=True, unique=True, max_length=320)
    display_name = StringField(max_length=255)
    avatar_url = StringField()

    # --- Email/password auth (US-E1-API-1) ---
    # Argon2id hash; None for OAuth-only accounts. Never returned by any API.
    password_hash = StringField()
    failed_login_attempts = IntField(default=0)
    last_failed_login_at = DateTimeField()
    locked_until = DateTimeField()
    # Single-use, time-boxed password-reset token (only the SHA-256 hash stored).
    password_reset_token_hash = StringField()
    password_reset_expires_at = DateTimeField()

    created_at = DateTimeField(default=utcnow)
    last_login_at = DateTimeField()

    # Bumped to invalidate all outstanding session JWTs for this user (e.g. on
    # account erasure — US-E2-API-3). The session token carries this value as a
    # claim and `get_current_user` rejects a token whose epoch is stale. A token
    # minted before this field existed has no claim and defaults to 0, matching
    # the default here, so existing sessions keep working until a bump.
    session_epoch = IntField(default=0)

    @property
    def has_password(self) -> bool:
        return bool(self.password_hash)

    def to_public_dict(self) -> dict:
        return {
            "id": str(self.id),
            "email": self.email,
            "display_name": self.display_name,
            "avatar_url": self.avatar_url,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "last_login_at": self.last_login_at.isoformat() if self.last_login_at else None,
        }
