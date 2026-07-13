"""Shared "append a message to a conversation" logic.

Used by both the REST persistence endpoint
(``POST /conversations/<id>/messages``) and the streaming automation endpoint,
so message creation, attachment linking, and conversation titling/bumping
never drift between the two call sites.
"""
from __future__ import annotations

from mongoengine.errors import ValidationError

from app.models.chat_attachment import ChatAttachment
from app.models.chat_message import ROLE_USER, ChatMessage, MessageContent
from app.models.conversation import Conversation
from app.models.types import utcnow

_TITLE_MAX = 80


def append_message(
    user,
    conversation: Conversation,
    role: str,
    *,
    text: str | None = None,
    kind: str | None = None,
    tool: str | None = None,
    result: dict | None = None,
    attachment_ids: list[str] | None = None,
    contents: list[MessageContent] | None = None,
) -> tuple[ChatMessage, list[dict]]:
    """Create+save a ``ChatMessage``, link owned attachments, title/bump the
    conversation. Returns ``(message, linked_attachment_dicts)``."""
    user_id = str(user.id)

    message = ChatMessage(
        conversation_id=str(conversation.id),
        user_id=user_id,
        role=role,
        kind=kind,
        text=text,
        contents=contents or [],
        tool=tool,
        result=result or None,
    )
    message.save()

    linked: list[dict] = []
    for aid in (attachment_ids or []):
        try:
            att = ChatAttachment.objects(id=str(aid), user_id=user_id).first()
        except ValidationError:  # not a valid ObjectId — skip, never 500
            continue
        if att is None or (att.message_id and att.message_id != str(message.id)):
            continue
        att.conversation_id = str(conversation.id)
        att.message_id = str(message.id)
        att.save()
        linked.append(att.to_public_dict())

    # Title the conversation from its first user message; always bump updated_at.
    if role == ROLE_USER and not conversation.title and isinstance(text, str) and text.strip():
        conversation.title = text.strip()[:_TITLE_MAX]
    conversation.updated_at = utcnow()
    conversation.save()

    return message, linked
