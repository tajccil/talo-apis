"""Answer a recall/aggregate question from the knowledge base across ALL
connected apps at once ("What did Sarah ask me yesterday?", "Show everything
about John").

A sibling of :mod:`app.automation.chat_reply`: same never-raise / None-on-failure
contract, but it asks :mod:`app.services.context_manager` for the knowledge base
as PRIMARY evidence (``knowledge_priority=True``) and uses the quality model,
since synthesising across sources benefits from the stronger tier. The system
prompt (supplied by ``context_manager``/``prompt_builder``) instructs the model
to answer only from the provided knowledge and cite the source app.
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


def _body(config, user, conversation_id, message):
    return context_manager.build_prompt(
        config, user, conversation_id, message,
        include_knowledge=True, knowledge_priority=True,
    )


def reply(config, user, conversation_id, message) -> tuple[str | None, dict]:
    if not is_enabled(config):
        return None, {}
    body, debug = _body(config, user, conversation_id, message)
    api_key = config.get("GEMINI_API_KEY")
    model = config.get("GEMINI_MODEL") or "gemini-2.5-pro"
    timeout = config.get("LLM_TIMEOUT_SECONDS") or 20
    try:
        resp = requests.post(_ENDPOINT.format(model=model), params={"key": api_key}, json=body, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        log.warning("knowledge_reply request failed: %s", exc)
        return None, debug
    if resp.status_code != 200:
        log.warning("knowledge_reply Gemini HTTP %s: %s", resp.status_code, resp.text[:400])
        return None, debug
    try:
        text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
    except Exception as exc:  # noqa: BLE001
        log.warning("knowledge_reply unparseable output: %s", exc)
        return None, debug
    text = (text or "").strip()
    return (text or None), debug


def stream_reply(config, user, conversation_id, message, on_chunk) -> tuple[str | None, dict]:
    if not is_enabled(config):
        return None, {}
    body, debug = _body(config, user, conversation_id, message)
    api_key = config.get("GEMINI_API_KEY")
    model = config.get("GEMINI_MODEL") or "gemini-2.5-pro"
    timeout = config.get("LLM_TIMEOUT_SECONDS") or 20
    try:
        resp = requests.post(
            _STREAM_ENDPOINT.format(model=model), params={"key": api_key, "alt": "sse"},
            json=body, timeout=timeout, stream=True,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("knowledge_reply stream request failed: %s", exc)
        return None, debug
    if resp.status_code != 200:
        log.warning("knowledge_reply stream Gemini HTTP %s", resp.status_code)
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
        except Exception:  # noqa: BLE001
            continue
        if delta:
            chunks.append(delta)
            on_chunk(delta)
    text = "".join(chunks).strip()
    return (text or None), debug
