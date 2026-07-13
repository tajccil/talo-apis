"""A stable, durable fact remembered about a user long-term (ChatGPT-style
memory) — e.g. "prefers TypeScript", "company is Acme Corp", "connected
Outlook". NOT a log of every conversation; only reusable, durable facts land
here, proposed by :mod:`app.automation.memory_extractor` after a turn or added
manually via the memory API.

``category`` is a free string, not a fixed enum: the set of useful categories
(language preference, tone, connected services, automation preferences, ...)
is expected to grow as the extraction prompt evolves, and Mongo is
schema-lazy anyway, so there is no cost to leaving it open.

Conflicting facts are handled by superseding, never overwriting in place: an
old row is marked ``status="superseded"`` (kept for an audit trail) and a new
row is created — see :func:`app.services.memory_service.apply_extraction`.
"""
from __future__ import annotations

from mongoengine import DateTimeField, Document, FloatField, StringField

from app.models.types import utcnow

SOURCE_EXTRACTED = "extracted"
SOURCE_MANUAL = "manual"

STATUS_ACTIVE = "active"
STATUS_SUPERSEDED = "superseded"


class UserMemory(Document):
    meta = {
        "collection": "user_memories",
        "indexes": [
            {"fields": ["user_id", "category"]},
            {"fields": ["user_id", "-updated_at"]},
        ],
    }

    user_id = StringField(required=True)
    category = StringField(required=True, max_length=50)
    content = StringField(required=True)
    confidence_score = FloatField(default=0.7, min_value=0.0, max_value=1.0)
    source = StringField(choices=(SOURCE_EXTRACTED, SOURCE_MANUAL), default=SOURCE_EXTRACTED)
    status = StringField(choices=(STATUS_ACTIVE, STATUS_SUPERSEDED), default=STATUS_ACTIVE)
    superseded_by = StringField()
    created_at = DateTimeField(default=utcnow)
    updated_at = DateTimeField(default=utcnow)

    def to_public_dict(self) -> dict:
        return {
            "memory_id": str(self.id),
            "category": self.category,
            "content": self.content,
            "confidence_score": self.confidence_score,
            "source": self.source,
            "status": self.status,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
