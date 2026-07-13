"""Free-form, memory-aware conversational replies for a message that matched
no automation tool and has no images to look at (see ``vision.py`` for the
image-aware equivalent). This is the ONE call site where
:mod:`app.services.context_manager` (long-term memory + cross-conversation
retrieval) actually reaches Gemini — deliberately confined to
``collect_service``'s smalltalk "offtopic" fallback, never tool-routing. Same
never-raise, fully-offline-fallback contract as the rest of this package:
any failure returns ``None`` so the caller falls back to
``smalltalk.reply``'s static refusal.
"""
from __future__ import annotations

import json
import logging

import requests

from app.services import context_manager

log = logging.getLogger(__name__)

_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
_STREAM_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent"


def is_enabled(config) -> bool:
    return bool(config.get("LLM_ASSIST_ENABLED") and config.get("GEMINI_API_KEY"))


def reply(config, user, conversation_id, message) -> tuple[str | None, dict]:
    """Non-streaming context-aware reply. Returns ``(text_or_None, retrieval_debug)``
    — ``retrieval_debug`` is returned even on failure so the caller can still
    persist what was attempted."""
    if not is_enabled(config):
        return None, {}
    body, debug = context_manager.build_prompt(config, user, conversation_id, message)
    api_key = config.get("GEMINI_API_KEY")
    model = config.get("GEMINI_MODEL") or "gemini-2.5-pro"
    timeout = config.get("LLM_TIMEOUT_SECONDS") or 20
    try:
        resp = requests.post(_ENDPOINT.format(model=model), params={"key": api_key}, json=body, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 — best-effort; never break the chat turn
        log.warning("chat_reply request failed: %s", exc)
        return None, debug
    if resp.status_code != 200:
        log.warning("chat_reply Gemini HTTP %s: %s", resp.status_code, resp.text[:400])
        return None, debug
    try:
        text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
    except Exception as exc:  # noqa: BLE001
        log.warning("chat_reply returned unparseable output: %s", exc)
        return None, debug
    text = (text or "").strip()
    return (text or None), debug


def stream_reply(config, user, conversation_id, message, on_chunk) -> tuple[str | None, dict]:
    """Streaming variant: reports each text delta to ``on_chunk`` as it
    arrives via Gemini's ``streamGenerateContent?alt=sse``. Returns the same
    ``(full_text_or_None, retrieval_debug)`` shape once the stream ends."""
    if not is_enabled(config):
        return None, {}
    body, debug = context_manager.build_prompt(config, user, conversation_id, message)
    api_key = config.get("GEMINI_API_KEY")
    model = config.get("GEMINI_MODEL") or "gemini-2.5-pro"
    timeout = config.get("LLM_TIMEOUT_SECONDS") or 20
    try:
        resp = requests.post(
            _STREAM_ENDPOINT.format(model=model), params={"key": api_key, "alt": "sse"},
            json=body, timeout=timeout, stream=True,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("chat_reply stream request failed: %s", exc)
        return None, debug
    if resp.status_code != 200:
        log.warning("chat_reply stream Gemini HTTP %s", resp.status_code)
        return None, debug

    chunks: list[str] = []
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
            chunks.append(delta)
            on_chunk(delta)
    text = "".join(chunks).strip()
    return (text or None), debug
