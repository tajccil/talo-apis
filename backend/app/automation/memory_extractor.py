"""Proposes long-term-memory updates from one exchange (a user message + the
assistant's reply), given the user's existing memories. A dedicated Gemini
call, kept alongside ``llm_extractor``/``vision`` with the same conventions
(REST via ``requests``, JSON-only response, never raises).

The model is handed the user's CURRENT active memories and asked to decide,
per candidate fact, whether it's genuinely new, an update to one of those
existing memories (superseding it), or nothing worth remembering — pushing
the "is this the same fact, revised?" judgement onto the LLM rather than
hand-written string-similarity heuristics.
"""
from __future__ import annotations

import json
import logging

import requests

log = logging.getLogger(__name__)

_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

_SYSTEM = (
    "You track STABLE, DURABLE facts about a user of an automation assistant — "
    "things like a preferred programming language, tone, company name, connected "
    "services (Azure, Outlook, GitHub, Slack, Google Workspace), or automation "
    "preferences. You are given the user's EXISTING remembered facts and one new "
    "exchange (their message + the assistant's reply). Do NOT record ephemeral, "
    "one-off details — only facts that would still be true and useful in a future, "
    "unrelated conversation.\n"
    "For each candidate fact you find (zero or more), decide:\n"
    '- "new": a fact not covered by any existing memory.\n'
    '- "update": the SAME slot as an existing memory, but with a new/changed value '
    "(e.g. existing 'prefers Python' + new message 'actually I use TypeScript now') "
    "— set supersedes_id to that existing memory's id.\n"
    '- "none": nothing worth remembering in this exchange.\n'
    "Respond with JSON ONLY: "
    '{"candidates": [{"category": "<short_snake_case>", "content": "<the fact, '
    'as a short sentence>", "confidence_score": <0..1>, "action": "new"|"update"|"none", '
    '"supersedes_id": "<existing memory id or omit>"}]}. '
    "Return {\"candidates\": []} when there is nothing durable in this exchange."
)


def is_enabled(config) -> bool:
    return bool(config.get("MEMORY_RETRIEVAL_ENABLED") and config.get("GEMINI_API_KEY"))


def extract_candidates(config, user_message: str, assistant_reply: str,
                        existing_memories: list[dict]) -> list[dict] | None:
    """Returns a list of candidate dicts, or ``None`` on any failure (never
    raises — this is a side effect of a completed turn, never load-bearing)."""
    if not is_enabled(config):
        return None

    existing_text = "\n".join(
        f"- id={m.get('memory_id')} [{m.get('category')}] {m.get('content')}"
        for m in existing_memories
    ) or "(none yet)"
    prompt = (
        f"Existing memories:\n{existing_text}\n\n"
        f"New exchange:\nUser: {user_message}\nAssistant: {assistant_reply}\n"
    )

    api_key = config.get("GEMINI_API_KEY")
    model = config.get("GEMINI_MODEL") or "gemini-2.5-pro"
    timeout = config.get("LLM_TIMEOUT_SECONDS") or 20
    body = {
        "systemInstruction": {"parts": [{"text": _SYSTEM}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
    }
    try:
        resp = requests.post(_ENDPOINT.format(model=model), params={"key": api_key}, json=body, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 — best-effort; never break the post-turn hook
        log.warning("memory_extractor request failed: %s", exc)
        return None
    if resp.status_code != 200:
        log.warning("memory_extractor Gemini HTTP %s: %s", resp.status_code, resp.text[:400])
        return None
    try:
        data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(text)
        candidates = parsed.get("candidates")
        return candidates if isinstance(candidates, list) else []
    except Exception as exc:  # noqa: BLE001
        log.warning("memory_extractor returned unparseable output: %s", exc)
        return None
