"""A single message inside a ``Conversation`` (a user turn or an assistant turn).

The frontend assembles the assistant's visible text itself (the automation chat
is stateless), so the client persists each rendered message here via
``POST /api/chat/conversations/<id>/messages``. ``kind`` mirrors the client's
render variants (text/collecting/result); ``result`` stores the raw read-tool
payload so a reopened conversation can re-render result cards. Attachments are
NOT embedded — they live in ``ChatAttachment`` linked by ``message_id`` and are
nested into ``to_public_dict`` by the read endpoints.

``contents`` is an optional, ordered list of rich content parts (text/image
today, extensible to pdf/audio/video later) added alongside the legacy flat
``text`` field. ``text`` is never removed or repurposed: every pre-existing
document has ``contents`` absent, and MongoEngine loads that as an empty list,
so every reader stays backward compatible without a migration (Mongo has none).
New writes populate both fields; ``contents`` entries reference an existing
``ChatAttachment`` by id rather than duplicating file bytes/URLs.
"""
from __future__ import annotations

from mongoengine import (
    DateTimeField,
    DictField,
    Document,
    EmbeddedDocument,
    EmbeddedDocumentListField,
    StringField,
)

from app.models.types import utcnow

ROLE_USER = "user"
ROLE_ASSISTANT = "assistant"

CONTENT_TEXT = "text"
CONTENT_IMAGE = "image"
# Future phases add "pdf"/"audio"/"video" here — no schema change needed,
# just a new allowed `type` value and frontend renderer.
_CONTENT_TYPES = (CONTENT_TEXT, CONTENT_IMAGE)


class MessageContent(EmbeddedDocument):
    type = StringField(required=True, choices=_CONTENT_TYPES)
    # Present when type == "text".
    text = StringField()
    # Present when type == "image" (and future binary types) — points at the
    # ChatAttachment that owns the actual bytes; never duplicated here.
    attachment_id = StringField()
    mime_type = StringField(max_length=100)

    def to_public_dict(self) -> dict:
        return {
            "type": self.type,
            "text": self.text,
            "attachment_id": self.attachment_id,
            "mime_type": self.mime_type,
        }


class ChatMessage(Document):
    meta = {
        "collection": "chat_messages",
        "indexes": [
            {"fields": ["conversation_id", "created_at"]},
            "user_id",
        ],
    }

    conversation_id = StringField(required=True)
    # Denormalized owner id: lets every read/ownership check and context load
    # scope by user without a join back to the conversation.
    user_id = StringField(required=True)
    role = StringField(required=True, choices=(ROLE_USER, ROLE_ASSISTANT))
    kind = StringField(max_length=30)
    text = StringField()
    contents = EmbeddedDocumentListField(MessageContent)
    tool = StringField(max_length=100)
    result = DictField()
    created_at = DateTimeField(default=utcnow)

    def to_public_dict(self, attachments: list | None = None) -> dict:
        return {
            "message_id": str(self.id),
            "conversation_id": self.conversation_id,
            "role": self.role,
            "kind": self.kind,
            "text": self.text,
            "contents": [c.to_public_dict() for c in self.contents] or None,
            "tool": self.tool,
            "result": self.result or None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "attachments": attachments or [],
        }
