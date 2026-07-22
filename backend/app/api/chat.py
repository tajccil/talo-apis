"""Chat API: conversations, messages, and file attachments for the assistant.

Two capabilities live here:

* **Attachments** (US-E0-API-2) — accept a PDF/photo upload, validate it, store
  it, and record a ``ChatAttachment`` marked ``queued``. Extraction of the file
  is a later story (US-E8-API-1).
* **Conversation history** — durable, ChatGPT-style conversations. The
  automation chat is stateless and the client assembles the assistant's visible
  text itself, so the client persists each rendered message here. Reads nest
  each message's attachments under the message they belong to. Every row is
  scoped to ``g.current_user`` so conversations stay isolated per user.
"""
from __future__ import annotations

import os
import uuid

from flask import Blueprint, current_app, g, jsonify, request, send_file
from mongoengine.errors import ValidationError
from werkzeug.utils import secure_filename

from app.api.params import int_arg
from app.auth.session import login_required
from app.models.chat_attachment import ATTACHMENT_QUEUED, ChatAttachment
from app.models.chat_message import ROLE_ASSISTANT, ROLE_USER, ChatMessage
from app.models.conversation import Conversation
from app.services.chat_message_service import append_message

chat_bp = Blueprint("chat", __name__, url_prefix="/api/chat")

# Accepted content-type -> stored file extension. Keys double as the allowlist.
_EXT_BY_TYPE = {
    "application/pdf": ".pdf",
    "image/jpeg": ".jpg",
    "image/png": ".png",
}

# Leading "magic bytes" each accepted type must actually start with. We sniff the
# real content instead of trusting the client-declared MIME header, so a
# disguised/executable file renamed to .pdf/.jpg/.png (or a spoofed Content-Type)
# is rejected rather than stored.
_MAGIC_BY_TYPE = {
    "application/pdf": (b"%PDF-",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/png": (b"\x89PNG",),  # canonical 4-byte PNG marker (full sig is 8 bytes)
}


def _content_matches(stream, content_type: str) -> bool:
    """True if the stream's leading bytes match the declared type's signature.
    Reads a small prefix and rewinds, so the later save sees the full file."""
    signatures = _MAGIC_BY_TYPE.get(content_type)
    if not signatures:
        return False
    stream.seek(0)
    head = stream.read(8)
    stream.seek(0)
    return any(head.startswith(sig) for sig in signatures)


_VALID_ROLES = (ROLE_USER, ROLE_ASSISTANT)


def _uid() -> str:
    return str(g.current_user.id)


def _optional_str(value) -> str | None:
    """Coerce an untrusted JSON value to a string field, or None.

    Anything non-string (a number, a list) would reach a StringField and raise a
    ValidationError at save time, i.e. a 500 from a malformed body.
    """
    if not isinstance(value, str):
        return None
    return value.strip() or None


def _err(slug: str, message: str, status: int):
    return jsonify({"error": slug, "message": message}), status


def _stream_size(stream) -> int:
    """Byte length of an upload stream without reading it into memory."""
    stream.seek(0, os.SEEK_END)
    size = stream.tell()
    stream.seek(0)
    return size


def _owned_conversation(conversation_id: str) -> Conversation | None:
    """Return the conversation iff it exists AND belongs to the current user."""
    try:
        return Conversation.objects(id=conversation_id, user_id=_uid()).first()
    except ValidationError:  # invalid ObjectId -> not found
        return None


def _owned_attachment(attachment_id: str) -> ChatAttachment | None:
    try:
        return ChatAttachment.objects(id=attachment_id, user_id=_uid()).first()
    except ValidationError:
        return None


def _attachments_by_message(conversation_id: str) -> dict[str, list]:
    """All of a conversation's attachments grouped by message_id (one query)."""
    grouped: dict[str, list] = {}
    for att in ChatAttachment.objects(conversation_id=conversation_id).order_by("created_at"):
        grouped.setdefault(att.message_id or "", []).append(att.to_public_dict())
    return grouped


# --- attachments ---------------------------------------------------------
@chat_bp.post("/attachments")
@login_required
def upload_attachment():
    """Store an uploaded PDF/JPEG/PNG and queue it for later extraction.

    Optionally accepts a ``conversation_id`` form field to pre-link the upload
    to a conversation; the message link is set when the message is saved.
    """
    file = request.files.get("file")
    if file is None or not file.filename:
        return _err("no_file",
                    "Attach a file under the 'file' field (multipart/form-data).", 400)

    content_type = (file.mimetype or "").split(";")[0].strip().lower()
    if content_type not in _EXT_BY_TYPE:
        return _err("unsupported_file_type",
                    "Only PDF, JPEG, and PNG files are accepted.", 400)

    max_bytes = int(current_app.config["CHAT_ATTACHMENT_MAX_BYTES"])
    size_bytes = _stream_size(file.stream)
    if size_bytes > max_bytes:
        return _err("file_too_large",
                    f"File exceeds the {max_bytes // (1024 * 1024)}MB limit.", 413)

    # Content sniffing: the file's real bytes must match its declared type. This
    # rejects a spoofed Content-Type or an executable renamed to .pdf/.jpg/.png,
    # rather than trusting the client-declared MIME header alone.
    if not _content_matches(file.stream, content_type):
        return _err("unsupported_file_type",
                    "The file content does not match its type. Only genuine PDF, JPEG, "
                    "and PNG files are accepted.", 400)

    # Only accept a conversation_id the caller actually owns; ignore otherwise.
    conversation_id = (request.form.get("conversation_id") or "").strip() or None
    if conversation_id and _owned_conversation(conversation_id) is None:
        return _err("not_found", "Conversation not found.", 404)

    upload_dir = current_app.config["CHAT_UPLOAD_DIR"]
    os.makedirs(upload_dir, exist_ok=True)
    stored_name = f"{uuid.uuid4().hex}{_EXT_BY_TYPE[content_type]}"
    dest = os.path.join(upload_dir, stored_name)
    file.save(dest)

    attachment = ChatAttachment(
        user_id=_uid(),
        conversation_id=conversation_id,
        filename=secure_filename(file.filename) or None,
        file_path=dest,
        content_type=content_type,
        size_bytes=size_bytes,
        status=ATTACHMENT_QUEUED,
    )
    attachment.save()
    # Term-date extraction (US-E8-API-1) is triggered explicitly by the client via
    # POST /api/term-dates/extract with this attachment's id — the upload handler
    # deliberately does not auto-extract (see app/api/term_dates.py).

    return jsonify(attachment.to_public_dict()), 200


@chat_bp.get("/attachments/<attachment_id>")
@login_required
def get_attachment(attachment_id):
    """Return one attachment's metadata (owner only)."""
    att = _owned_attachment(attachment_id)
    if att is None:
        return _err("not_found", "Attachment not found.", 404)
    return jsonify(att.to_public_dict()), 200


@chat_bp.get("/attachments/<attachment_id>/file")
@login_required
def download_attachment(attachment_id):
    """Stream the stored file back to its owner (inline so it can render)."""
    att = _owned_attachment(attachment_id)
    if att is None:
        return _err("not_found", "Attachment not found.", 404)
    if not att.file_path or not os.path.exists(att.file_path):
        return _err("file_missing", "The stored file is no longer available.", 404)
    return send_file(
        att.file_path,
        mimetype=att.content_type or "application/octet-stream",
        download_name=att.filename or os.path.basename(att.file_path),
        as_attachment=False,
    )


@chat_bp.delete("/attachments/<attachment_id>")
@login_required
def delete_attachment(attachment_id):
    """Delete an attachment's DB row and its stored file (owner only).

    So the composer's "remove" (×) truly deletes the upload rather than just
    hiding it — otherwise a removed file would reappear when the conversation's
    attachments are restored on reload.
    """
    att = _owned_attachment(attachment_id)
    if att is None:
        return _err("not_found", "Attachment not found.", 404)
    path = att.file_path
    att.delete()
    # Best-effort file cleanup; an already-missing file is not an error.
    if path:
        try:
            os.remove(path)
        except OSError:
            pass
    return jsonify({"deleted": True, "attachment_id": attachment_id}), 200


# --- conversations -------------------------------------------------------
@chat_bp.post("/conversations")
@login_required
def create_conversation():
    """Start a fresh conversation (its own independent context)."""
    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "").strip() or None
    convo = Conversation(user_id=_uid(), title=(title[:200] if title else None))
    convo.save()
    return jsonify(convo.to_public_dict(message_count=0)), 201


@chat_bp.get("/conversations")
@login_required
def list_conversations():
    """List the current user's conversations, most-recently-updated first."""
    limit = int_arg("limit", default=50, maximum=100, minimum=1)
    offset = int_arg("offset", default=0, maximum=100_000)
    query = Conversation.objects(user_id=_uid()).order_by("-updated_at")
    total = query.count()
    convos = query.skip(offset).limit(limit)
    return jsonify({
        "conversations": [c.to_public_dict() for c in convos],
        "count": total,
    }), 200


@chat_bp.get("/conversations/<conversation_id>")
@login_required
def get_conversation(conversation_id):
    """Full conversation: messages in order, attachments nested per message."""
    convo = _owned_conversation(conversation_id)
    if convo is None:
        return _err("not_found", "Conversation not found.", 404)
    by_message = _attachments_by_message(conversation_id)
    messages = ChatMessage.objects(conversation_id=conversation_id).order_by("created_at")
    msg_dicts = [m.to_public_dict(attachments=by_message.get(str(m.id), [])) for m in messages]
    return jsonify({
        "conversation": convo.to_public_dict(message_count=len(msg_dicts)),
        "messages": msg_dicts,
    }), 200


@chat_bp.get("/conversations/<conversation_id>/attachments")
@login_required
def list_conversation_attachments(conversation_id):
    """A conversation's uploaded attachments, newest-first (owner only).

    Unlike the message-nested list in ``get_conversation``, this includes
    attachments not yet linked to a message (``message_id`` is null) — which is
    how the automation composer uploads them. The client fetches this on load to
    restore the file chips (and their thumbnails) after a reload or a container
    restart, since the files persist in storage.
    """
    if _owned_conversation(conversation_id) is None:
        return _err("not_found", "Conversation not found.", 404)
    atts = ChatAttachment.objects(
        conversation_id=conversation_id, user_id=_uid()
    ).order_by("-created_at")
    return jsonify({"attachments": [a.to_public_dict() for a in atts]}), 200


@chat_bp.get("/conversations/<conversation_id>/summary")
@login_required
def get_conversation_summary(conversation_id):
    """The conversation's rolling summary (key decisions/facts/topics/entities),
    generated in the background after each turn — useful for a "conversation
    details" panel. 404 if none has been generated yet (e.g. a brand-new or
    very short conversation)."""
    if _owned_conversation(conversation_id) is None:
        return _err("not_found", "Conversation not found.", 404)
    from app.models.conversation_summary import ConversationSummary

    summary = ConversationSummary.objects(conversation_id=conversation_id).first()
    if summary is None:
        return _err("not_found", "No summary generated for this conversation yet.", 404)
    return jsonify(summary.to_public_dict()), 200


@chat_bp.get("/conversations/<conversation_id>/retrieval-debug")
@login_required
def get_retrieval_debug(conversation_id):
    """Which past conversations (and memories) were actually used for the
    most recent memory/retrieval-informed reply in this conversation — a
    transparency surface so "the AI just remembers" isn't a black box. Reads
    what was stored on the assistant message at generation time (see
    ``collect_service._persist_assistant_turn``); never recomputed, since a
    recomputation could disagree with what was actually used for that reply.
    """
    if _owned_conversation(conversation_id) is None:
        return _err("not_found", "Conversation not found.", 404)
    last = (
        ChatMessage.objects(
            conversation_id=conversation_id, role=ROLE_ASSISTANT, result__retrieved_context__exists=True,
        )
        .order_by("-created_at")
        .first()
    )
    if last is None:
        return jsonify({"retrieved_context": [], "memory_used": []}), 200
    return jsonify({
        "retrieved_context": (last.result or {}).get("retrieved_context", []),
        "memory_used": (last.result or {}).get("memory_used", []),
        "message_id": str(last.id),
    }), 200


@chat_bp.get("/conversations/<conversation_id>/messages")
@login_required
def list_messages(conversation_id):
    """Messages for a conversation (attachments nested), oldest first, paginated."""
    convo = _owned_conversation(conversation_id)
    if convo is None:
        return _err("not_found", "Conversation not found.", 404)
    limit = int_arg("limit", default=200, maximum=500, minimum=1)
    offset = int_arg("offset", default=0, maximum=1_000_000)
    by_message = _attachments_by_message(conversation_id)
    query = ChatMessage.objects(conversation_id=conversation_id).order_by("created_at")
    total = query.count()
    messages = query.skip(offset).limit(limit)
    return jsonify({
        "messages": [m.to_public_dict(attachments=by_message.get(str(m.id), [])) for m in messages],
        "count": total,
    }), 200


@chat_bp.post("/conversations/<conversation_id>/messages")
@login_required
def add_message(conversation_id):
    """Append a message to a conversation and link any uploaded attachments."""
    convo = _owned_conversation(conversation_id)
    if convo is None:
        return _err("not_found", "Conversation not found.", 404)

    data = request.get_json(silent=True) or {}
    role_raw = data.get("role")
    role = role_raw.strip().lower() if isinstance(role_raw, str) else ""
    if role not in _VALID_ROLES:
        return _err("bad_request", "'role' must be 'user' or 'assistant'.", 400)

    text = data.get("text")
    result = data.get("result")
    if result is not None and not isinstance(result, dict):
        return _err("bad_request", "'result' must be an object.", 400)

    requested_ids = data.get("attachment_ids")
    message, linked = append_message(
        g.current_user,
        convo,
        role,
        text=(text if isinstance(text, str) else None),
        kind=_optional_str(data.get("kind")),
        tool=_optional_str(data.get("tool")),
        result=result,
        attachment_ids=(requested_ids if isinstance(requested_ids, list) else None),
    )

    return jsonify(message.to_public_dict(attachments=linked)), 201


@chat_bp.delete("/conversations/<conversation_id>")
@login_required
def delete_conversation(conversation_id):
    """Delete a conversation with its messages and attachment files (owner only)."""
    convo = _owned_conversation(conversation_id)
    if convo is None:
        return _err("not_found", "Conversation not found.", 404)

    for att in ChatAttachment.objects(conversation_id=conversation_id, user_id=_uid()):
        try:
            if att.file_path and os.path.exists(att.file_path):
                os.remove(att.file_path)
        except OSError:
            pass  # best-effort; the DB row is what matters for the API
        att.delete()

    ChatMessage.objects(conversation_id=conversation_id, user_id=_uid()).delete()
    convo.delete()
    return jsonify({"deleted": True, "conversation_id": conversation_id}), 200
