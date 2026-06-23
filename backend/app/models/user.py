"""Application user, identified by their Google subject id (never a password)."""
from __future__ import annotations

from mongoengine import DateTimeField, Document, StringField

from app.models.types import utcnow


class User(Document):
    meta = {
        "collection": "users",
        "indexes": [
            {"fields": ["google_subject_id"], "unique": True},
            {"fields": ["email"], "unique": True},
        ],
    }

    google_subject_id = StringField(required=True, unique=True, max_length=255)
    email = StringField(required=True, unique=True, max_length=320)
    display_name = StringField(max_length=255)
    avatar_url = StringField()
    created_at = DateTimeField(default=utcnow)
    last_login_at = DateTimeField()

    def to_public_dict(self) -> dict:
        return {
            "id": str(self.id),
            "email": self.email,
            "display_name": self.display_name,
            "avatar_url": self.avatar_url,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "last_login_at": self.last_login_at.isoformat() if self.last_login_at else None,
        }
