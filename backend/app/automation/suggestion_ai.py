"""AI ranking + copy personalisation for suggestion candidates (US-E4-API-4).

Given the candidates the rule plugins produced, asks Gemini to pick the most
relevant one and write its user-facing ``short_message``/``reason``. Mirrors
the exact call shape ``app/automation/llm_extractor.py::_post_json`` already
established (systemInstruction + JSON-mode generationConfig, a
``CircuitBreaker``-wrapped POST, degrade-to-``None`` on any failure) rather
than building a second Gemini integration from scratch -- each Gemini-calling
module in this codebase (``llm_extractor.py``, ``knowledge_reply.py``,
``email_flow.py``) already keeps its own small local copy of this shape
rather than sharing one, so this follows the same convention instead of
reaching into another module's private helpers.

Never blocks a suggestion on an AI outage: any failure (missing key, network
error, timeout, malformed JSON, an unrecognised ``source`` in the response)
returns ``None``, and the caller (``suggestion_engine.run_suggestion_engine``)
falls back to ``suggestion_engine.placeholder_rank`` -- the deterministic
ranking that already exists for exactly this purpose.
"""
from __future__ import annotations

import json
import logging

import requests

from app.integrations.core.circuit_breaker import CircuitBreaker
from app.models.suggestion import Suggestion

log = logging.getLogger(__name__)

_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

# Separate breaker instance (not llm_extractor's) so a suggestion-ranking
# outage can't trip -- or be masked by -- the chat's own intent-extraction
# breaker; same fail_max/reset_timeout convention.
_breaker = CircuitBreaker(fail_max=5, reset_timeout=30.0, name="gemini-suggestions")

_SYSTEM = (
    "You are ranking proactive suggestions for a personal-assistant app. You are "
    "given a JSON list of candidate suggestions, each with a `source`, a plain "
    "`title`, and a rule-assigned `priority`. Pick the ONE most relevant candidate "
    "for the user right now, and write a short, warm, specific `short_message` and a "
    "one-sentence `reason` explaining why it matters -- grounded ONLY in the facts "
    "given, never inventing details not present in the candidate. Respond with JSON "
    'ONLY, shaped exactly as: {"source": "<the chosen candidate\'s source>", '
    '"short_message": "...", "reason": "..."}'
)


def is_enabled(config) -> bool:
    return bool(config.get("LLM_ASSIST_ENABLED") and config.get("GEMINI_API_KEY"))


def _timeout(config) -> float:
    # NFR: "Gemini calls: 30s timeout" -- a dedicated key so this doesn't
    # silently change the existing LLM_TIMEOUT_SECONDS convention used
    # elsewhere (chat intent extraction etc.), which is out of scope here.
    return config.get("SUGGESTION_AI_TIMEOUT_SECONDS") or 30


def _model(config) -> str:
    return config.get("GEMINI_MODEL") or "gemini-2.5-pro"


def rank_and_personalize(config, user, candidates: list[Suggestion]) -> Suggestion | None:
    """Pick and personalise the best candidate, or ``None`` on any failure
    (empty candidates, disabled/unconfigured, network/timeout, malformed
    response, or an unrecognised ``source``) -- the caller falls back to the
    placeholder ranking on ``None``."""
    if not candidates:
        return None
    if not is_enabled(config):
        return None

    by_source = {c.source: c for c in candidates}
    prompt_candidates = [
        {"source": c.source, "title": c.title, "priority": c.priority} for c in candidates
    ]
    body = {
        "systemInstruction": {"parts": [{"text": _SYSTEM}]},
        "contents": [{
            "role": "user",
            "parts": [{"text": json.dumps({"candidates": prompt_candidates}, ensure_ascii=False)}],
        }],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.3},
    }
    try:
        resp = _breaker.call(
            requests.post, _ENDPOINT.format(model=_model(config)),
            params={"key": config.get("GEMINI_API_KEY")}, json=body, timeout=_timeout(config),
        )
    except Exception as exc:  # noqa: BLE001 — degrade to the placeholder, never raise
        log.warning("suggestion_ai: Gemini request failed: %s", exc)
        return None
    if resp.status_code != 200:
        log.warning("suggestion_ai: Gemini HTTP %s: %s", resp.status_code, resp.text[:400])
        return None
    try:
        text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(text)
    except Exception as exc:  # noqa: BLE001
        log.warning("suggestion_ai: Gemini returned unparseable output: %s", exc)
        return None

    chosen_source = parsed.get("source") if isinstance(parsed, dict) else None
    winner = by_source.get(chosen_source)
    if winner is None:
        log.warning("suggestion_ai: Gemini chose an unrecognised source=%r", chosen_source)
        return None

    short_message = parsed.get("short_message")
    reason = parsed.get("reason")
    if isinstance(short_message, str) and short_message.strip():
        winner.short_message = short_message.strip()
    if isinstance(reason, str) and reason.strip():
        winner.reason = reason.strip()
    return winner
