"""A file a user uploaded in chat (e.g. a PDF/photo of school term dates).

US-E0-API-2 is the upload/storage half only: a row is created with
``status="queued"``. The actual term-date extraction (a Gemini call) is
US-E8-API-1, which reads whatever this stores.
"""
from __future__ import annotations

from mongoengine import DateTimeField, Document, IntField, StringField

from app.models.types import utcnow

ATTACHMENT_QUEUED = "queued"
ATTACHMENT_PROCESSING = "processing"
ATTACHMENT_DONE = "done"
ATTACHMENT_FAILED = "failed"


class ChatAttachment(Document):
    meta = {
        "collection": "chat_attachments",
        "indexes": ["user_id", "-created_at", "conversation_id", "message_id"],
    }

    user_id = StringField(required=True)
    # Optional links into the conversation/message an attachment belongs to.
    # Nullable so an upload can happen before its message is saved (the message
    # POST links them), and so pre-existing rows stay valid.
    conversation_id = StringField()
    message_id = StringField()
    filename = StringField(max_length=255)
    file_path = StringField(required=True)
    content_type = StringField(required=True, max_length=100)
    size_bytes = IntField(min_value=0)
    status = StringField(
        required=True,
        default=ATTACHMENT_QUEUED,
        choices=(ATTACHMENT_QUEUED, ATTACHMENT_PROCESSING, ATTACHMENT_DONE, ATTACHMENT_FAILED),
    )
    created_at = DateTimeField(default=utcnow)

    def to_public_dict(self) -> dict:
        return {
            "attachment_id": str(self.id),
            "conversation_id": self.conversation_id,
            "message_id": self.message_id,
            "filename": self.filename,
            "content_type": self.content_type,
            "size_bytes": self.size_bytes,
            "status": self.status,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
