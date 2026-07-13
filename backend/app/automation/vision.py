"""Read an uploaded file (image or PDF) with Gemini's multimodal model.

When a user attaches a file and asks about its contents, this sends the file
inline to Gemini and returns a plain-text answer. Best-effort by design: any
failure — no key, file too big, unsupported type, network, bad response — returns
``None`` so the caller falls back to the honest "I can't read it" reply. It only
*reads* the file the user just uploaded; it grants no new privileges.
"""
from __future__ import annotations

import base64
import logging
import os

import requests

log = logging.getLogger(__name__)

_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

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
