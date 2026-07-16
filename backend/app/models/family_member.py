"""A member of a user's household — many per user (children, a partner, ...).

Holds the fields downstream personalisation reads: ``date_of_birth`` drives
gift-reminder rules (E4) and age-aware copy; ``school`` anchors term-date
extraction (E8). Both are optional so a member can be added with just a name
and filled in later.

Removal is a **soft delete**: ``DELETE`` stamps ``deleted_at`` and default reads
filter ``deleted_at=None`` (CAT 01), so a removed child can be audited/restored
and never silently vanishes from history. Genuine erasure (US-E2-API-3) is a
separate, deliberate hard delete.
"""
from __future__ import annotations

from mongoengine import DateTimeField, Document, StringField

from app.models.types import utcnow

RELATIONSHIP_CHILD = "child"
RELATIONSHIP_PARTNER = "partner"
RELATIONSHIP_OTHER = "other"


class FamilyMember(Document):
    meta = {
        "collection": "family_members",
        "indexes": [
            "user_id",
            {"fields": ["user_id", "deleted_at"]},
        ],
    }

    user_id = StringField(required=True)
    name = StringField(required=True, max_length=255)
    # Free-ish label ("child", "partner", ...); defaults to child since the
    # product is built around a parent managing their children.
    relationship = StringField(default=RELATIONSHIP_CHILD, max_length=50)
    date_of_birth = DateTimeField()
    school = StringField(max_length=255)

    created_at = DateTimeField(default=utcnow)
    updated_at = DateTimeField(default=utcnow)
    deleted_at = DateTimeField()

    def to_public_dict(self) -> dict:
        return {
            "id": str(self.id),
            "name": self.name,
            "relationship": self.relationship,
            # Date-only ISO string (the time component is never meaningful here).
            "date_of_birth": self.date_of_birth.date().isoformat() if self.date_of_birth else None,
            "school": self.school,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
