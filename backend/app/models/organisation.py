"""An organisation mentioned in the user's data. ``domain`` (email domains) is a
secondary join key — a Person can be linked to an Org by their email domain when
no explicit company is known.
"""
from __future__ import annotations

from mongoengine import DateTimeField, Document, ListField, StringField

from app.models.types import utcnow


class Organisation(Document):
    meta = {
        "collection": "organisations",
        "indexes": [
            {"fields": ["user_id", "deleted_at"]},
            {"fields": ["user_id", "domain"]},
        ],
    }

    user_id = StringField(required=True)
    name = StringField(required=True, max_length=255)
    aliases = ListField(StringField())
    domain = ListField(StringField())  # email domains, e.g. "acme.com"

    created_at = DateTimeField(default=utcnow)
    updated_at = DateTimeField(default=utcnow)
    deleted_at = DateTimeField()

    def to_public_dict(self) -> dict:
        return {
            "id": str(self.id),
            "name": self.name,
            "aliases": list(self.aliases or []),
            "domain": list(self.domain or []),
        }
