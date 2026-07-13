"""Read an uploaded file (image or PDF) with Gemini's multimodal model.

When a user attaches a file and asks about its contents, this sends the file
inline to Gemini and returns a plain-text answer. Best-effort by design: any
failure — no key, file too big, unsupported type, network, bad response — returns
``None`` so the caller falls back to the honest "I can't read it" reply. It only
*reads* the file the user just uploaded; it grants no new privileges.
"""
from __future__ import annotations

import base64
import json
import logging
import os

import requests

log = logging.getLogger(__name__)

_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
_STREAM_ENDPOINT = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent"
)

# Gemini inline_data is capped (~20MB per request); uploads are already <=10MB.
_MAX_INLINE_BYTES = 15 * 1024 * 1024
# The multimodal types Gemini reads and that the upload endpoint accepts.
_SUPPORTED = ("image/jpeg", "image/png", "application/pdf")

_INSTRUCTION = (
    "You are helping a user understand a file they just uploaded in a chat. "
    "Answer their question about it directly and concisely. If it is an image, "
    "describe what it shows and read out any visible text. If it is a document, "
    "summarise the parts relevant to their question. Reply in plain conversational "
    "prose — no markdown, asterisks, bullet characters or headings, since the chat "
    "shows plain text. Never say you are an AI model or that you cannot see the file."
)

# Used by read_conversation/stream_conversation, which may see more than one
# image spanning several turns of the same conversation (automatic multimodal
# memory), not just the single file the user just attached.
_CONVERSATION_INSTRUCTION = (
    "You are having a conversation with a user who has uploaded one or more images "
    "earlier in this chat. You may be shown more than one image from this "
    "conversation; use whichever is relevant (most recent first) to answer their "
    "current question, even if they don't re-attach it or explicitly mention it. "
    "Use the conversation history for context on what was already discussed. "
    "Reply in plain conversational prose — no markdown, asterisks, bullet characters "
    "or headings, since the chat shows plain text. Never say you are an AI model or "
    "that you cannot see the images."
)


def is_enabled(config) -> bool:
    """Vision needs the same Gemini key/flag as the rest of the LLM assist."""
    return bool(config.get("LLM_ASSIST_ENABLED") and config.get("GEMINI_API_KEY"))


def read_attachment(config, file_path: str, content_type: str, question: str) -> str | None:
    """Answer ``question`` about the file at ``file_path``; None on any failure."""
    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype not in _SUPPORTED or not file_path or not os.path.exists(file_path):
        return None
    try:
        size = os.path.getsize(file_path)
        if size == 0 or size > _MAX_INLINE_BYTES:
            return None
        with open(file_path, "rb") as fh:
            data_b64 = base64.b64encode(fh.read()).decode("ascii")
    except OSError as exc:
        log.warning("vision: cannot read %s: %s", file_path, exc)
        return None

    api_key = config.get("GEMINI_API_KEY")
    model = config.get("GEMINI_MODEL") or "gemini-2.5-pro"
    timeout = config.get("LLM_VISION_TIMEOUT_SECONDS") or 45
    question = (question or "").strip() or "What is in this file? Describe it."
    body = {
        "systemInstruction": {"parts": [{"text": _INSTRUCTION}]},
        "contents": [{
            "role": "user",
            "parts": [
                {"text": question},
                {"inline_data": {"mime_type": ctype, "data": data_b64}},
            ],
        }],
        "generationConfig": {"temperature": 0.2},
    }
    try:
        resp = requests.post(
            _ENDPOINT.format(model=model), params={"key": api_key}, json=body, timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001 — best-effort; never break the chat turn
        log.warning("vision request failed: %s", exc)
        return None
    if resp.status_code != 200:
        log.warning("vision Gemini HTTP %s: %s", resp.status_code, resp.text[:400])
        return None
    try:
        data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"]
    except Exception as exc:  # noqa: BLE001
        log.warning("vision returned unparseable output: %s", exc)
        return None
    text = (text or "").strip()
    return text or None


def _encode_images(images: list[tuple[str, str]]) -> list[dict]:
    """Best-effort base64-encode each ``(file_path, content_type)`` pair.

    Any image that fails to read (missing, too big, unsupported type) is
    skipped rather than aborting the whole call — a stale/deleted file must
    never take down an otherwise-answerable multi-image question.
    """
    parts = []
    for file_path, content_type in images:
        ctype = (content_type or "").split(";")[0].strip().lower()
        if ctype not in _SUPPORTED or not file_path or not os.path.exists(file_path):
            continue
        try:
            size = os.path.getsize(file_path)
            if size == 0 or size > _MAX_INLINE_BYTES:
                continue
            with open(file_path, "rb") as fh:
                data_b64 = base64.b64encode(fh.read()).decode("ascii")
        except OSError as exc:
            log.warning("vision: cannot read %s: %s", file_path, exc)
            continue
        parts.append({"inline_data": {"mime_type": ctype, "data": data_b64}})
    return parts


def _conversation_body(images: list[tuple[str, str]], question: str, history: str | None) -> dict | None:
    image_parts = _encode_images(images)
    if not image_parts:
        return None
    question = (question or "").strip() or "What is in these images? Describe them."
    text_parts = []
    if history:
        text_parts.append({"text": f"Conversation so far:\n{history}"})
    text_parts.append({"text": question})
    return {
        "systemInstruction": {"parts": [{"text": _CONVERSATION_INSTRUCTION}]},
        "contents": [{"role": "user", "parts": text_parts + image_parts}],
        "generationConfig": {"temperature": 0.2},
    }


def read_conversation(
    config, images: list[tuple[str, str]], question: str, history: str | None = None
) -> str | None:
    """Answer ``question`` using up to N images (oldest-first) plus the
    conversation transcript. Same best-effort contract as :func:`read_attachment`:
    ``None`` on any failure (no images decodable, no key, network, bad response).
    """
    body = _conversation_body(images, question, history)
    if body is None:
        return None

    api_key = config.get("GEMINI_API_KEY")
    model = config.get("GEMINI_MODEL") or "gemini-2.5-pro"
    timeout = config.get("LLM_VISION_TIMEOUT_SECONDS") or 45
    try:
        resp = requests.post(
            _ENDPOINT.format(model=model), params={"key": api_key}, json=body, timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001 — best-effort; never break the chat turn
        log.warning("vision conversation request failed: %s", exc)
        return None
    if resp.status_code != 200:
        log.warning("vision conversation Gemini HTTP %s: %s", resp.status_code, resp.text[:400])
        return None
    try:
        data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"]
    except Exception as exc:  # noqa: BLE001
        log.warning("vision conversation returned unparseable output: %s", exc)
        return None
    text = (text or "").strip()
    return text or None


def stream_conversation(config, images: list[tuple[str, str]], question: str, history: str | None = None):
    """Generator yielding incremental text deltas for the same multi-image
    conversational answer :func:`read_conversation` produces in one shot.

    Uses Gemini's ``streamGenerateContent?alt=sse`` variant. Yields nothing (an
    empty generator) on any failure — the caller falls back the same way a
    ``None`` from :func:`read_conversation` would be handled.
    """
    body = _conversation_body(images, question, history)
    if body is None:
        return

    api_key = config.get("GEMINI_API_KEY")
    model = config.get("GEMINI_MODEL") or "gemini-2.5-pro"
    timeout = config.get("LLM_VISION_TIMEOUT_SECONDS") or 45
    try:
        resp = requests.post(
            _STREAM_ENDPOINT.format(model=model),
            params={"key": api_key, "alt": "sse"},
            json=body,
            timeout=timeout,
            stream=True,
        )
    except Exception as exc:  # noqa: BLE001 — best-effort; never break the chat turn
        log.warning("vision stream request failed: %s", exc)
        return
    if resp.status_code != 200:
        log.warning("vision stream Gemini HTTP %s", resp.status_code)
        return

    for raw_line in resp.iter_lines(decode_unicode=True):
        if not raw_line or not raw_line.startswith("data:"):
            continue
        payload = raw_line[len("data:"):].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            chunk = json.loads(payload)
            delta = chunk["candidates"][0]["content"]["parts"][0]["text"]
        except Exception:  # noqa: BLE001 — a malformed chunk must not kill the stream
            continue
        if delta:
            yield delta
