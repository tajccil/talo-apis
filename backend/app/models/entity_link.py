"""The one generic edge of the personal knowledge graph.

An ``EntityLink`` connects a source (a :class:`KnowledgeItem`, or another entity)
to an entity (:class:`Person`/:class:`Project`/:class:`Organisation`) with a
``relation`` and the ``occurred_at`` time of the underlying item. One edge type
serves every traversal — "everything about John" (query by
``entity_type``+``entity_id`` newest-first), "who is on Project Alpha" (query by
project + ``relation="member"``), and cascade-delete when an item is removed
(query by ``source_type``+``source_id``).

The unique ``(user_id, source_id, entity_id, relation)`` index makes re-linking
the same item idempotent, so a re-sync updates rather than duplicates edges.
"""
from __future__ import annotations

from mongoengine import DateTimeField, Document, FloatField, StringField

from app.models.types import utcnow

# source_type
SRC_KNOWLEDGE_ITEM = "knowledge_item"
SRC_PERSON = "person"
SRC_PROJECT = "project"
SRC_ORGANISATION = "organisation"

# entity_type
ENT_PERSON = "person"
ENT_PROJECT = "project"
ENT_ORGANISATION = "organisation"

# relation
REL_SENDER = "sender"
REL_RECIPIENT = "recipient"
REL_CC = "cc"
REL_ATTENDEE = "attendee"
REL_MENTIONED = "mentioned"
REL_ASSIGNEE = "assignee"
REL_MEMBER = "member"
REL_WORKS_AT = "works_at"


class EntityLink(Document):
    meta = {
        "collection": "entity_links",
        "indexes": [
            {"fields": ["user_id", "entity_type", "entity_id", "-occurred_at"]},
            {"fields": ["user_id", "source_type", "source_id"]},
            {"fields": ["user_id", "source_id", "entity_id", "relation"], "unique": True},
        ],
    }

    user_id = StringField(required=True)
    source_type = StringField(
        required=True,
        choices=(SRC_KNOWLEDGE_ITEM, SRC_PERSON, SRC_PROJECT, SRC_ORGANISATION),
    )
    source_id = StringField(required=True)  # KnowledgeItem id (or "from" entity id)
    entity_type = StringField(required=True, choices=(ENT_PERSON, ENT_PROJECT, ENT_ORGANISATION))
    entity_id = StringField(required=True)
    relation = StringField(required=True)
    mention_text = StringField()  # the raw string that resolved here (resolution audit)
    confidence = FloatField(default=0.7, min_value=0.0, max_value=1.0)
    occurred_at = DateTimeField()  # the source item's timestamp (drives recency queries)
    created_at = DateTimeField(default=utcnow)

    def to_public_dict(self) -> dict:
        return {
            "source_type": self.source_type,
            "source_id": self.source_id,
            "entity_type": self.entity_type,
            "entity_id": self.entity_id,
            "relation": self.relation,
            "confidence": self.confidence,
            "occurred_at": self.occurred_at.isoformat() if self.occurred_at else None,
        }
