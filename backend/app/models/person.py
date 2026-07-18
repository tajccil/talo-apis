"""A canonical person in the user's world, resolved across every connected app.

The same human shows up as an email sender, a calendar attendee, and an Outlook
contact — all carrying the same email address. :class:`Person` is the single
node those all link to (via :class:`app.models.entity_link.EntityLink`), so
"show me everything about John" is one graph traversal rather than three
per-app searches. Email is the strong join key; names are a fuzzy fallback.

Merges are non-destructive (mirroring :class:`UserMemory`'s supersede pattern):
when two Persons turn out to be one, the loser is marked ``status="merged"``
with ``merged_into`` pointing at the survivor (kept for an audit trail and
reversibility), and its edges are repointed. Interaction counts/last-seen are
NOT stored as mutable counters (they'd double-count on re-sync) — derive them
from the edge collection.
"""
from __future__ import annotations

from mongoengine import (
    DateTimeField,
    Document,
    FloatField,
    ListField,
    StringField,
)

from app.models.types import utcnow

STATUS_ACTIVE = "active"
STATUS_MERGED = "merged"

ORIGIN_CONTACT = "contact"
ORIGIN_EMAIL = "email"
ORIGIN_CALENDAR = "calendar"
ORIGIN_MENTION = "mention"


class Person(Document):
    meta = {
        "collection": "persons",
        "indexes": [
            {"fields": ["user_id", "status"]},
            {"fields": ["user_id", "emails"]},  # multikey — the resolution workhorse
            {"fields": ["user_id", "source_contact_id"]},
            {"fields": ["user_id", "deleted_at"]},
        ],
    }

    user_id = StringField(required=True)
    display_name = StringField(required=True, max_length=255)
    names = ListField(StringField())  # normalized name variants / aliases
    emails = ListField(StringField())  # lowercased; the strong join key
    phones = ListField(StringField())
    company = StringField()
    title = StringField()
    relationship = StringField(max_length=50)  # free label (colleague/family/client/...)

    source_provider = StringField()  # e.g. "microsoft"
    source_contact_id = StringField()  # set when seeded from a Contact (authoritative)
    origin = StringField(
        choices=(ORIGIN_CONTACT, ORIGIN_EMAIL, ORIGIN_CALENDAR, ORIGIN_MENTION),
        default=ORIGIN_MENTION,
    )
    confidence = FloatField(default=0.7, min_value=0.0, max_value=1.0)

    status = StringField(choices=(STATUS_ACTIVE, STATUS_MERGED), default=STATUS_ACTIVE)
    merged_into = StringField()  # id of the surviving Person when status="merged"

    created_at = DateTimeField(default=utcnow)
    updated_at = DateTimeField(default=utcnow)
    deleted_at = DateTimeField()

    def to_public_dict(self) -> dict:
        return {
            "id": str(self.id),
            "display_name": self.display_name,
            "emails": list(self.emails or []),
            "phones": list(self.phones or []),
            "company": self.company,
            "title": self.title,
            "relationship": self.relationship,
            "confidence": self.confidence,
            "status": self.status,
        }
