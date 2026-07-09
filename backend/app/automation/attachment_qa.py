"""Answer a user's question about an uploaded file using Gemini's vision.

When a user uploads a PDF or image in chat and then asks about it ("what's in
this?", "summarise it", "what dates are in here?"), this reads the stored file
and asks Gemini the user's question *about that file*, returning a friendly,
plain-text answer.

This generalises what US-E8-API-1 needs (term-date extraction) into an
open-ended "understand my file" capability. It is feature-gated on the Gemini
key and NEVER raises — any failure returns ``None`` so the caller can fall back
to a friendly "I can't read it right now" message and the chat keeps working.

Gemini reads PDFs and images inline (base64). Office docs (.docx) are not
inline-readable and would need a text-extraction step first — out of scope here.
"""
from __future__ import annotations

import base64
import logging
import os

import requests

from app.automation import llm_extractor

log = logging.getLogger(__name__)

_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

# Content types Gemini can read directly as inline data.
SUPPORTED_TYPES = {"application/pdf", "image/jpeg", "image/png"}

_SYSTEM = (
    "You are a warm, helpful assistant. The user uploaded a file (a PDF or an image) in "
    "a chat and is asking about it. You are given the file and their question. Read the "
    "file and answer their question directly.\n"
    "How to answer:\n"
    "- Lead with a one-line, friendly summary of what the file is (e.g. \"This looks like a "
    "school newsletter.\").\n"
    "- Then answer exactly what they asked. If they ask what's in it, give the key points as a "
    "few short bullet lines. If they ask something specific (a date, name, amount, deadline), "
    "answer it precisely and quote the relevant text.\n"
    "- If the file doesn't contain what they asked for, say so kindly and tell them what it "
    "does contain, then suggest what you can help with.\n"
    "- Write natural, plain sentences. No JSON, no markdown code fences, no headings.\n"
    "- Be concise and specific; don't pad."
)


def _content_type(attachment) -> str:
    return (attachment.content_type or "").split(";")[0].strip().lower()


def is_supported(attachment) -> bool:
    return _content_type(attachment) in SUPPORTED_TYPES


def unavailable_message(attachment) -> str:
    """Friendly fallback when we can't actually read the file."""
    name = getattr(attachment, "filename", None) or "your file"
    if not is_supported(attachment):
        return (f"I've saved \"{name}\", but I can only read the contents of PDFs and images "
                "(JPEG/PNG) right now. If you can share it as a PDF or a photo, I'll read it for you.")
    return (f"I've saved \"{name}\" and I can normally read PDFs and images, but I couldn't "
            "analyse it just now. Please try asking again in a moment.")


def answer(config, attachment, question: str, history: str | None = None) -> str | None:
    """Return Gemini's plain-text answer about the file, or ``None`` on any failure."""
    if not llm_extractor.is_enabled(config):
        return None
    if not is_supported(attachment):
        return None
    path = getattr(attachment, "file_path", None)
    if not path or not os.path.exists(path):
        log.warning("Attachment file missing on disk: %s", path)
        return None
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        log.warning("Could not read attachment file: %s", exc)
        return None

    api_key = config.get("GEMINI_API_KEY")
    model = config.get("GEMINI_MODEL") or "gemini-2.5-pro"
    # File analysis (especially multi-page PDFs) is slower than text prompts.
    timeout = max(int(config.get("LLM_TIMEOUT_SECONDS") or 20), 45)

    question = (question or "").strip() or "What is in this file?"
    intro = f"Conversation so far:\n{history}\n\n" if (history or "").strip() else ""
    parts = [
        {"inline_data": {"mime_type": _content_type(attachment), "data": base64.b64encode(raw).decode("ascii")}},
        {"text": f"{intro}The user's question about this file: {question}"},
    ]
    body = {
        "systemInstruction": {"parts": [{"text": _SYSTEM}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"temperature": 0.2},
    }
    try:
        resp = requests.post(_ENDPOINT.format(model=model), params={"key": api_key}, json=body, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 — never break the chat
        log.warning("Gemini file-QA request failed: %s", exc)
        return None
    if resp.status_code != 200:
        log.warning("Gemini file-QA HTTP %s: %s", resp.status_code, resp.text[:400])
        return None
    try:
        data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"]
    except Exception as exc:  # noqa: BLE001
        log.warning("Gemini file-QA returned unparseable output: %s", exc)
        return None
    text = (text or "").strip()
    return text or None
