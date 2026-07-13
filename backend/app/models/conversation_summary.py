"""A conversation's rolling summary — one row per conversation, overwritten
(not appended) as the conversation grows.

This is what gets embedded for semantic retrieval (see
:mod:`app.services.embedding_service`), not the raw transcript: it's already
short and information-dense, which keeps retrieval scoring aligned with what
actually gets injected into a later prompt, and avoids needing to chunk an
unbounded transcript to embed it well.
"""
from __future__ import annotations

from mongoengine import DateTimeField, Document, IntField, ListField, StringField

from app.models.types import utcnow


class ConversationSummary(Document):
    meta = {
        "collection": "conversation_summaries",
        "indexes": [
            {"fields": ["conversation_id"], "unique": True},
            "user_id",
        ],
    }

    conversation_id = StringField(required=True, unique=True)
    user_id = StringField(required=True)
    summary = StringField(required=True)
    key_decisions = ListField(StringField())
    important_facts = ListField(StringField())
    topics = ListField(StringField())
    entities = ListField(StringField())
    # How many ChatMessage rows existed when this summary was (re)generated —
    # the cheap staleness check for "does this need regenerating yet".
    message_count_at_summary = IntField(default=0)
    created_at = DateTimeField(default=utcnow)
    updated_at = DateTimeField(default=utcnow)

    def embedding_text(self) -> str:
        """The text actually handed to the embedding model: the prose summary
        plus topics/entities as extra keyword-dense lines, so a query like
        "how do I refresh the token?" scores well even if that exact phrase
        never appears in the summary sentence itself."""
        parts = [self.summary or ""]
        if self.topics:
            parts.append("Topics: " + ", ".join(self.topics))
        if self.entities:
            parts.append("Entities: " + ", ".join(self.entities))
        return "\n".join(p for p in parts if p)

    def to_public_dict(self) -> dict:
        return {
            "conversation_id": self.conversation_id,
            "summary": self.summary,
            "key_decisions": self.key_decisions,
            "important_facts": self.important_facts,
            "topics": self.topics,
            "entities": self.entities,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
