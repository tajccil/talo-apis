"""Chat API: file attachments for the chat assistant.

US-E0-API-2 — accept a PDF/photo upload (e.g. a photo of school term dates),
validate its type and size, store it, and record a ``ChatAttachment`` marked
``queued``. Extracting the dates from the file is a later story (US-E8-API-1);
this endpoint only stores and queues.
"""
from __future__ import annotations

import os
import uuid

from flask import Blueprint, current_app, g, jsonify, request
from werkzeug.utils import secure_filename

from app.auth.session import login_required
from app.models.chat_attachment import ATTACHMENT_QUEUED, ChatAttachment

chat_bp = Blueprint("chat", __name__, url_prefix="/api/chat")

# Accepted content-type -> stored file extension. Keys double as the allowlist.
_EXT_BY_TYPE = {
    "application/pdf": ".pdf",
    "image/jpeg": ".jpg",
    "image/png": ".png",
}


def _stream_size(stream) -> int:
    """Byte length of an upload stream without reading it into memory."""
    stream.seek(0, os.SEEK_END)
    size = stream.tell()
    stream.seek(0)
    return size


@chat_bp.post("/attachments")
@login_required
def upload_attachment():
    """Store an uploaded PDF/JPEG/PNG and queue it for later extraction."""
    file = request.files.get("file")
    if file is None or not file.filename:
        return jsonify({
            "error": "no_file",
            "message": "Attach a file under the 'file' field (multipart/form-data).",
        }), 400

    content_type = (file.mimetype or "").split(";")[0].strip().lower()
    if content_type not in _EXT_BY_TYPE:
        return jsonify({
            "error": "unsupported_file_type",
            "message": "Only PDF, JPEG, and PNG files are accepted.",
        }), 400

    max_bytes = int(current_app.config["CHAT_ATTACHMENT_MAX_BYTES"])
    size_bytes = _stream_size(file.stream)
    if size_bytes > max_bytes:
        return jsonify({
            "error": "file_too_large",
            "message": f"File exceeds the {max_bytes // (1024 * 1024)}MB limit.",
        }), 413

    upload_dir = current_app.config["CHAT_UPLOAD_DIR"]
    os.makedirs(upload_dir, exist_ok=True)
    stored_name = f"{uuid.uuid4().hex}{_EXT_BY_TYPE[content_type]}"
    dest = os.path.join(upload_dir, stored_name)
    file.save(dest)

    attachment = ChatAttachment(
        user_id=str(g.current_user.id),
        filename=secure_filename(file.filename) or None,
        file_path=dest,
        content_type=content_type,
        size_bytes=size_bytes,
        status=ATTACHMENT_QUEUED,
    )
    attachment.save()
    # TODO(US-E8-API-1): trigger term-date extraction for this attachment.

    return jsonify(attachment.to_public_dict()), 200
