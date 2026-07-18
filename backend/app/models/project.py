"""A project/topic the user works on, mentioned across emails, meetings, tasks,
and notes. Membership and document links live in
:class:`app.models.entity_link.EntityLink` (a single edge source of truth), NOT
in a list field on this document — so "who is on Project Alpha" and "everything
about Project Alpha" are uniform edge traversals.
"""
from __future__ import annotations

from mongoengine import DateTimeField, Document, ListField, StringField

from app.models.types import utcnow

STATUS_ACTIVE = "active"
STATUS_ARCHIVED = "archived"


class Project(Document):
    meta = {
        "collection": "projects",
        "indexes": [
            {"fields": ["user_id", "status"]},
            {"fields": ["user_id", "deleted_at"]},
        ],
    }

    user_id = StringField(required=True)
    name = StringField(required=True, max_length=255)
    aliases = ListField(StringField())
    keywords = ListField(StringField())
    description = StringField()
    status = StringField(choices=(STATUS_ACTIVE, STATUS_ARCHIVED), default=STATUS_ACTIVE)

    created_at = DateTimeField(default=utcnow)
    updated_at = DateTimeField(default=utcnow)
    deleted_at = DateTimeField()

    def to_public_dict(self) -> dict:
        return {
            "id": str(self.id),
            "name": self.name,
            "aliases": list(self.aliases or []),
            "status": self.status,
        }
