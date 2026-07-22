"""Per-conversation context for the assistant.

Loads a single conversation's own history so the chat can continue naturally,
avoid re-asking answered details, resolve references like "the PDF I uploaded
earlier", and offer follow-up suggestions.

Isolation is by construction: context is only ever read by
``(user_id, conversation_id)``. A fresh conversation has no history, and nothing
from another conversation (or another user) can leak in.
"""
from __future__ import annotations

from mongoengine.errors import ValidationError

from app.automation import llm_extractor
from app.models.chat_attachment import ChatAttachment
from app.models.chat_message import ROLE_USER, ChatMessage

_HISTORY_LIMIT = 12
_IMAGE_MEMORY_WINDOW = 4
_IMAGE_TYPES = ("image/jpeg", "image/png")
_ATTACHMENT_HINTS = (
    "pdf", "document", "the doc", "attachment", "file i", "the file",
    "uploaded", "upload", "photo", "image", "picture", "earlier",
)
# Phrases that mean "answer about the file I just uploaded" even without naming
# it explicitly (e.g. "what is in the content", "summarise this"). Specific
# enough that they don't hijack ordinary requests.
_CONTENT_CUES = (
    "content", "what is in", "what's in", "whats in", "in this", "in the file",
    "read this", "read the", "what does it say", "what does this say",
    "what does it contain", "summarize this", "summarise this", "summary of this",
    "explain this", "describe this", "extract", "this file", "this pdf",
    "this image", "this photo", "this document", "about this file",
    "tell me about this", "analyse this", "analyze this",
)

# Deterministic follow-up suggestions per tool, used when the LLM assist is off.
_TOOL_SUGGESTIONS = {
    "weather_current": ["Show the multi-day forecast", "What should I wear today?"],
    "weather_forecast": ["What's the weather right now?"],
    "maps_search_places": ["Get directions there", "Show more options nearby"],
    "maps_get_directions": ["Find places near the destination"],
    "gmail_search_messages": ["Draft a reply", "Summarise these emails"],
    "gmail_send_email": ["Check for a response later"],
    "calendar_list_events": ["Create a new event", "Am I free tomorrow?"],
    "calendar_create_event": ["Invite someone to it", "Add a Google Meet link"],
    "tasks_list_tasks": ["Add a new task", "Mark one complete"],
    "contacts_search_contacts": ["Email this contact"],
}


def load_recent_messages(user, conversation_id, limit=_HISTORY_LIMIT):
    """The conversation's most recent messages, oldest-first, owner-scoped."""
    if not conversation_id:
        return []
    msgs = (
        ChatMessage.objects(conversation_id=conversation_id, user_id=str(user.id))
        .order_by("-created_at")
        .limit(limit)
    )
    return list(reversed(list(msgs)))


def load_all_messages(user, conversation_id):
    """Every message in the conversation, oldest-first, owner-scoped — used
    for summarization, which needs the whole transcript rather than the
    bounded recent-history window ``load_recent_messages`` provides for
    per-turn prompt-building."""
    if not conversation_id:
        return []
    return list(
        ChatMessage.objects(conversation_id=conversation_id, user_id=str(user.id)).order_by("created_at")
    )


def build_history_text(messages) -> str:
    """A compact transcript string for an LLM prompt."""
    lines = []
    for m in messages:
        who = "User" if m.role == ROLE_USER else "Assistant"
        text = (m.text or "").strip() or (f"[{m.tool}]" if m.tool else "")
        if text:
            lines.append(f"{who}: {text}")
    return "\n".join(lines)


def recent_attachments(user, conversation_id):
    """A conversation's attachments, newest-first (owner-scoped)."""
    if not conversation_id:
        return []
    return list(
        ChatAttachment.objects(conversation_id=conversation_id, user_id=str(user.id))
        .order_by("-created_at")
    )


def recent_image_attachments(user, conversation_id, limit=_IMAGE_MEMORY_WINDOW):
    """This conversation's last ``limit`` image attachments, oldest-first.

    This is the automatic multimodal memory window: every conversational turn
    that doesn't match a tool automatically gets these images handed to Gemini
    alongside the question, so a follow-up like "who issued it?" resolves
    without the user re-uploading or the message needing to contain a keyword
    hinting at a file. Bounded so the window can't grow unbounded cost/size as
    a conversation accumulates images; scoped to this user + conversation only.
    """
    if not conversation_id:
        return []
    atts = (
        ChatAttachment.objects(
            conversation_id=conversation_id,
            user_id=str(user.id),
            content_type__in=_IMAGE_TYPES,
        )
        .order_by("-created_at")
        .limit(limit)
    )
    return list(reversed(list(atts)))


def attachment_objects_by_ids(user, attachment_ids):
    """Owner-scoped ``ChatAttachment`` rows for the given ids (this turn's files).

    The composer sends the ids of files it attached to the message, so the flow
    can act on the actual upload instead of guessing from hint words. Unknown or
    malformed ids are skipped; a bad id must never 500 a chat turn.
    """
    if not attachment_ids:
        return []
    out = []
    for aid in attachment_ids:
        if not isinstance(aid, str):
            continue
        try:
            att = ChatAttachment.objects(id=aid, user_id=str(user.id)).first()
        except ValidationError:  # not a valid ObjectId
            att = None
        if att is not None:
            out.append(att)
    return out


def attachments_by_ids(user, attachment_ids):
    """Public dicts for :func:`attachment_objects_by_ids` (safe for API replies)."""
    return [att.to_public_dict() for att in attachment_objects_by_ids(user, attachment_ids)]


def resolve_referenced_attachment(message, user, conversation_id):
    """If the message refers to an earlier upload, return that attachment's dict.

    Deterministic and cheap: when the text hints at a file ("the PDF",
    "the document I uploaded", "earlier"), return the most relevant attachment in
    this conversation so the caller can act on a concrete ``attachment_id``. When
    the phrasing names a type ("the pdf", "the photo") the newest attachment of
    that type wins; otherwise the newest attachment overall.
    """
    low = (message or "").lower()
    if not any(hint in low for hint in _ATTACHMENT_HINTS):
        return None
    atts = recent_attachments(user, conversation_id)  # newest-first
    if not atts:
        return None
    if "pdf" in low or "document" in low:
        pdf = next((a for a in atts if a.content_type == "application/pdf"), None)
        if pdf:
            return pdf.to_public_dict()
    if any(w in low for w in ("photo", "image", "picture", "png", "jpg", "jpeg")):
        img = next((a for a in atts if (a.content_type or "").startswith("image/")), None)
        if img:
            return img.to_public_dict()
    return atts[0].to_public_dict()


def attachment_query_target(message, user, conversation_id):
    """Return the ChatAttachment a message is asking about, else ``None``.

    Triggers when the message explicitly references an upload (``_ATTACHMENT_HINTS``)
    or carries a content-question cue (``_CONTENT_CUES``) AND the conversation has
    at least one attachment. Prefers a type named in the text (pdf/photo),
    otherwise the newest upload. Returns the model object (not a dict) so the
    caller can read its stored file.
    """
    low = (message or "").lower()
    if not (any(h in low for h in _ATTACHMENT_HINTS) or any(c in low for c in _CONTENT_CUES)):
        return None
    atts = recent_attachments(user, conversation_id)  # newest-first
    if not atts:
        return None
    if "pdf" in low or "document" in low:
        pdf = next((a for a in atts if a.content_type == "application/pdf"), None)
        if pdf:
            return pdf
    if any(w in low for w in ("photo", "image", "picture", "png", "jpg", "jpeg")):
        img = next((a for a in atts if (a.content_type or "").startswith("image/")), None)
        if img:
            return img
    return atts[0]


def follow_up_suggestions(config, schema, history_text, message):
    """Up to 4 short follow-up suggestions from conversation context.

    Uses the Gemini assist when configured; otherwise a deterministic per-tool
    map. Never raises — returns ``[]`` when it has nothing useful. Suggestions
    that the backend cannot execute for this schema are dropped.
    """
    raw: list[str] = []
    if llm_extractor.is_enabled(config):
        suggestions = llm_extractor.suggest(config, history_text, message)
        if suggestions:
            raw = list(suggestions[:4])
    if not raw and schema is not None:
        raw = list(_TOOL_SUGGESTIONS.get(schema.tool, []))[:4]
    return _executable_suggestions(schema, raw)


def _executable_suggestions(schema, suggestions: list[str]) -> list[str]:
    """Drop suggestion chips that the current schema cannot actually honour."""
    if not suggestions:
        return []
    tool = getattr(schema, "tool", None) if schema is not None else None
    out = []
    for s in suggestions:
        low = (s or "").lower()
        # Contact create no longer requires email — "add without email" is fine.
        # But never suggest an email-required path we can't skip when phone-only
        # create is already supported (legacy LLM wording).
        if tool == "contacts_create_contact" and "must" in low and "email" in low:
            continue
        out.append(s)
    return out[:4]
