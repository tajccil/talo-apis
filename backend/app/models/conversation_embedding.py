"""Mongo-side bookkeeping for a conversation's embedding — NOT the vector
itself (that lives only in Qdrant; duplicating a 768-float array into Mongo
would be pure storage waste and a sync-drift risk).

This row answers cheap existence/bookkeeping questions ("has this conversation
been embedded yet? at what summary version?") that Mongo indexes are suited
for, and is what re-establishes references from Qdrant point ids back to
``Conversation`` if the collection is ever rebuilt/reindexed.
"""
from __future__ import annotations

from mongoengine import DateTimeField, Document, IntField, StringField

from app.models.types import utcnow


class ConversationEmbedding(Document):
    meta = {
        "collection": "conversation_embeddings",
        "indexes": [
            {"fields": ["conversation_id"], "unique": True},
            "user_id",
        ],
    }

    conversation_id = StringField(required=True, unique=True)
    user_id = StringField(required=True)
    # Deterministic uuid5(conversation_id) — makes re-embedding the same
    # conversation an idempotent upsert rather than an accumulating duplicate.
    qdrant_point_id = StringField(required=True)
    embedding_model = StringField(required=True)
    embedded_summary_version = IntField(default=0)
    dimension = IntField(required=True)
    created_at = DateTimeField(default=utcnow)
    updated_at = DateTimeField(default=utcnow)

    def to_public_dict(self) -> dict:
        return {
            "conversation_id": self.conversation_id,
            "embedding_model": self.embedding_model,
            "embedded_summary_version": self.embedded_summary_version,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
