"""A chat conversation: an independent, persistent session for one user.

Each conversation owns its own message history (``ChatMessage``) and keeps its
own context — nothing from one conversation leaks into another. ``title`` is
derived from the first user message when unset. ``updated_at`` is bumped every
time a message is appended so the sidebar can list most-recent first.
"""
from __future__ import annotations

from mongoengine import DateTimeField, DictField, Document, StringField

from app.models.types import utcnow


class Conversation(Document):
    meta = {
        "collection": "conversations",
        "indexes": ["user_id", "-updated_at"],
    }

    user_id = StringField(required=True)
    title = StringField(max_length=200)
    # The provider (google|microsoft) the user has used/chosen in THIS
    # conversation. Once set, provider-neutral routing reuses it instead of
    # re-asking "Google or Microsoft?" every time (see collect_service).
    preferred_provider = StringField(choices=("google", "microsoft"))
    # The Gmail search/read results most recently shown in this conversation
    # (``{"results": [{"message_id", "thread_id", "subject", "from", "date"},
    # ...]}``), newest-first. Stored server-side (like ``preferred_provider``)
    # rather than in the client-carried ``state`` dict, since a synthesised
    # email answer is a terminal ``matched: false`` reply and the frontend only
    # round-trips ``state`` forward for ``matched: true`` turns -- see
    # app.automation.email_flow / collect_service._recall_email_context.
    email_context = DictField()
    created_at = DateTimeField(default=utcnow)
    updated_at = DateTimeField(default=utcnow)

    def to_public_dict(self, message_count: int | None = None) -> dict:
        out = {
            "conversation_id": str(self.id),
            "title": self.title,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
        if message_count is not None:
            out["message_count"] = message_count
        return out
