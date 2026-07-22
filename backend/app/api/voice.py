"""Voice API — speech-to-text and text-to-speech over a pluggable provider.

Two endpoints:

* ``POST /api/voice/transcribe``  {audio_base64, encoding, sample_rate_hz} -> {text}
* ``POST /api/voice/synthesize``  {text} -> {audio_base64, mime_type}

The route layer only validates input, resolves the active provider
(``voice_service.build_provider`` — stub by default, Google when configured),
and maps the voice error taxonomy to HTTP. No provider/business logic lives
here, so switching providers never touches this file.

Contract guarantees:
* Every response carries a ``request_id`` (also on the ``X-Request-Id`` header);
  error bodies are ``{"error", "message", "request_id"}`` and never a stack trace.
* Missing credentials / unavailable provider -> **503 voice_unavailable**, never 500.
* Silent / unrecognizable audio -> **200 {"text": ""}**, never an error.
"""
from __future__ import annotations

import base64
import binascii
import uuid

from flask import Blueprint, current_app, g, jsonify, request

from app.auth.session import login_required
from app.integrations.voice import service as voice_service
from app.integrations.voice.base import (
    SUPPORTED_ENCODINGS,
    VoiceTimeoutError,
    VoiceUnavailableError,
    VoiceUpstreamError,
    VoiceError,
)

voice_bp = Blueprint("voice", __name__, url_prefix="/api/voice")

# Fallbacks if the config keys are absent (they are set in app.config.Config).
_DEFAULT_MAX_AUDIO_BYTES = 10 * 1024 * 1024  # 10 MB decoded
_DEFAULT_MAX_TEXT_CHARS = 5000


def _request_id() -> str:
    return uuid.uuid4().hex


def _ok(payload: dict, request_id: str, status: int = 200):
    resp = jsonify(payload)
    resp.status_code = status
    resp.headers["X-Request-Id"] = request_id
    return resp


def _err(slug: str, message: str, status: int, request_id: str):
    resp = jsonify({"error": slug, "message": message, "request_id": request_id})
    resp.status_code = status
    resp.headers["X-Request-Id"] = request_id
    return resp


def _json_body(request_id: str):
    """Parse a JSON object body. Returns ``(data, None)`` or ``(None, error_response)``."""
    if not request.is_json:
        return None, _err(
            "validation_error",
            "Request Content-Type must be application/json.",
            400,
            request_id,
        )
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return None, _err("validation_error", "Request body must be a JSON object.", 400, request_id)
    return data, None


def _map_voice_error(exc: VoiceError, request_id: str):
    """Voice taxonomy -> HTTP. Missing creds/unavailable -> 503 (never 500)."""
    if isinstance(exc, VoiceTimeoutError):
        return _err("voice_timeout", "The voice provider timed out.", 504, request_id)
    if isinstance(exc, VoiceUpstreamError):
        return _err("voice_upstream_error", "The voice provider failed to process the request.", 502, request_id)
    # VoiceUnavailableError and any other VoiceError -> controlled 503.
    return _err(
        "voice_unavailable",
        str(exc) or "The voice feature is currently unavailable.",
        503,
        request_id,
    )


@voice_bp.post("/transcribe")
@login_required
def transcribe():
    """Transcribe base64 audio to text (speech-to-text)."""
    request_id = _request_id()
    data, error = _json_body(request_id)
    if error:
        return error

    # --- audio_base64 ---
    audio_b64 = data.get("audio_base64")
    if audio_b64 is None or (isinstance(audio_b64, str) and not audio_b64.strip()):
        return _err("validation_error", "'audio_base64' is required.", 400, request_id)
    if not isinstance(audio_b64, str):
        return _err("validation_error", "'audio_base64' must be a base64-encoded string.", 400, request_id)
    try:
        audio = base64.b64decode(audio_b64, validate=True)
    except (binascii.Error, ValueError):
        return _err("validation_error", "'audio_base64' is not valid base64.", 400, request_id)

    max_audio = int(current_app.config.get("VOICE_MAX_AUDIO_BYTES") or _DEFAULT_MAX_AUDIO_BYTES)
    if len(audio) > max_audio:
        return _err(
            "payload_too_large",
            f"Decoded audio exceeds the {max_audio}-byte limit.",
            413,
            request_id,
        )

    # --- encoding ---
    encoding = data.get("encoding")
    if not encoding or not isinstance(encoding, str):
        return _err("validation_error", "'encoding' is required.", 400, request_id)
    encoding = encoding.strip().upper()
    if encoding not in SUPPORTED_ENCODINGS:
        return _err(
            "validation_error",
            f"Unsupported 'encoding'. Supported: {', '.join(SUPPORTED_ENCODINGS)}.",
            400,
            request_id,
        )

    # --- sample_rate_hz ---
    sample_rate = data.get("sample_rate_hz")
    if sample_rate is None:
        return _err("validation_error", "'sample_rate_hz' is required.", 400, request_id)
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int):
        return _err("validation_error", "'sample_rate_hz' must be a positive integer.", 400, request_id)
    if sample_rate <= 0:
        return _err("validation_error", "'sample_rate_hz' must be a positive integer.", 400, request_id)

    try:
        provider = voice_service.build_provider(current_app.config)
        text = provider.transcribe(audio, encoding=encoding, sample_rate_hz=sample_rate)
    except VoiceError as exc:
        return _map_voice_error(exc, request_id)

    return _ok({"text": text or ""}, request_id)


@voice_bp.post("/synthesize")
@login_required
def synthesize():
    """Synthesize speech audio from text (text-to-speech)."""
    request_id = _request_id()
    data, error = _json_body(request_id)
    if error:
        return error

    text = data.get("text")
    if text is None:
        return _err("validation_error", "'text' is required.", 400, request_id)
    if not isinstance(text, str):
        return _err("validation_error", "'text' must be a string.", 400, request_id)
    if not text.strip():
        return _err("validation_error", "'text' must not be empty.", 400, request_id)

    max_chars = int(current_app.config.get("VOICE_MAX_TEXT_CHARS") or _DEFAULT_MAX_TEXT_CHARS)
    if len(text) > max_chars:
        return _err(
            "validation_error",
            f"'text' exceeds the {max_chars}-character limit.",
            400,
            request_id,
        )

    try:
        provider = voice_service.build_provider(current_app.config)
        result = provider.synthesize(text)
    except VoiceError as exc:
        return _map_voice_error(exc, request_id)

    audio_b64 = base64.b64encode(result.audio).decode("ascii")
    return _ok({"audio_base64": audio_b64, "mime_type": result.mime_type}, request_id)
