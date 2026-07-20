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

from mongoengine import (
    DateTimeField,
    Document,
    EmbeddedDocument,
    EmbeddedDocumentListField,
    StringField,
)

from app.models.types import utcnow

RELATIONSHIP_CHILD = "child"
RELATIONSHIP_PARTNER = "partner"
RELATIONSHIP_OTHER = "other"

# Where a term-date record came from. Only chat uploads exist today (US-E8-API-1),
# but the field is kept so a future manual-entry path is distinguishable.
TERM_DATE_SOURCE_CHAT = "chat_upload"


class TermDate(EmbeddedDocument):
    """A single school term/holiday range for a child (US-E8-API-1).

    Embedded on :class:`FamilyMember` (not its own collection) so it is owned by,
    and erased with, the family-member document — no separate retention (CAT 12).
    Only ever written by ``POST /api/term-dates/confirm`` after the parent has
    confirmed the extracted dates; extraction alone never persists one.
    """

    label = StringField(required=True, max_length=255)
    start_date = DateTimeField(required=True)
    end_date = DateTimeField(required=True)
    source = StringField(default=TERM_DATE_SOURCE_CHAT, max_length=50)
    confirmed_at = DateTimeField(default=utcnow)

    def to_public_dict(self) -> dict:
        return {
            "label": self.label,
            # Date-only ISO strings (the time component is never meaningful here).
            "start_date": self.start_date.date().isoformat() if self.start_date else None,
            "end_date": self.end_date.date().isoformat() if self.end_date else None,
            "source": self.source,
        }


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
    # School term/holiday ranges, extracted from an uploaded PDF/photo and saved
    # only after the parent confirms them (US-E8-API-1). Empty by default; every
    # existing document loads unchanged. Not exposed on ``to_public_dict`` — it is
    # surfaced via the term-dates endpoints and (US-E8-API-2) the daily brief.
    term_dates = EmbeddedDocumentListField(TermDate)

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
