"""Turn a normalized connected-app item (email/event/contact/task/note) into
structured knowledge — summary, topics, action items, deadlines, mentioned
people/orgs/projects, priority, sentiment, follow-up.

A near-clone of :mod:`app.automation.llm_extractor`'s design: REST Gemini
``generateContent`` with ``responseMimeType: application/json``, its own
``CircuitBreaker``, and the same NEVER-RAISE contract. Crucially, extraction is
best-effort enrichment layered on top of storage: when the LLM is unavailable
(no key, breaker open, bad JSON) ``extract_knowledge`` returns a
``_deterministic_fallback`` derived from the raw item, so a ``KnowledgeItem`` is
always usable — Phase-1 persistence never depends on this module.

Gated by ``KNOWLEDGE_SYNC_ENABLED`` (distinct from ``MEMORY_RETRIEVAL_ENABLED``
which gates conversation embedding), so knowledge extraction can be turned on
independently of the conversation-memory stack.
"""
from __future__ import annotations

import json
import logging
import re

import requests

from app.integrations.core.circuit_breaker import CircuitBreaker

log = logging.getLogger(__name__)

# Bump when the prompt/output contract changes so stored items re-enrich.
EXTRACTOR_VERSION = "v1"

_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
_breaker = CircuitBreaker(fail_max=5, reset_timeout=30.0, name="gemini-knowledge")

_SYSTEM = (
    "You extract structured knowledge from a user's personal data item (an email, "
    "calendar event, contact, task, or note) so a personal assistant can recall it "
    "later. Respond with JSON ONLY, shaped exactly as:\n"
    '{"summary": "<=2 sentences", "topics": ["..."], '
    '"action_items": [{"text": "...", "owner": "<name/email or empty>", "due": "<YYYY-MM-DD or empty>"}], '
    '"deadlines": [{"label": "...", "date": "<YYYY-MM-DD>"}], '
    '"people": ["names or emails mentioned in the CONTENT"], '
    '"orgs": ["organisations mentioned"], "projects": ["project names mentioned"], '
    '"dates": ["YYYY-MM-DD dates mentioned"], '
    '"priority": "low|normal|high", "importance": 0.0, '
    '"sentiment": "positive|neutral|negative", '
    '"follow_up": "<one line: what the user should do next, or empty>"}\n'
    "Rules: base every field ONLY on the provided item; never invent facts. Use empty "
    "lists/strings when nothing applies. `importance` is 0..1 (how much it likely matters "
    "to the user). Keep the summary concise and factual."
)

# Generic mention tokens that must never become a knowledge 'person'.
_STOPWORDS = {"me", "you", "team", "all", "everyone", "someone", "mom", "dad", "them", "us"}


def is_enabled(config) -> bool:
    return bool(config.get("KNOWLEDGE_SYNC_ENABLED") and config.get("GEMINI_API_KEY"))


def _model(config) -> str:
    # Extraction is a background batch task, not latency-critical, but it is also
    # high-volume — use the fast tier to keep cost/throughput reasonable.
    return config.get("LLM_FAST_MODEL") or config.get("GEMINI_MODEL") or "gemini-2.5-flash"


def _post_json(config, system: str, prompt: str) -> dict | None:
    api_key = config.get("GEMINI_API_KEY")
    model = _model(config)
    timeout = config.get("LLM_TIMEOUT_SECONDS") or 20
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
    }
    try:
        resp = _breaker.call(
            requests.post, _ENDPOINT.format(model=model), params={"key": api_key}, json=body, timeout=timeout
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("knowledge_extractor: Gemini request failed: %s", exc)
        return None
    if resp.status_code != 200:
        log.warning("knowledge_extractor: Gemini HTTP %s: %s", resp.status_code, resp.text[:400])
        return None
    try:
        data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(text)
    except Exception as exc:  # noqa: BLE001
        log.warning("knowledge_extractor: unparseable output: %s", exc)
        return None
    return parsed if isinstance(parsed, dict) else None


def extract_knowledge(config, item_type: str, normalized: dict) -> dict:
    """Return the structured-knowledge fields for a normalized item.

    ALWAYS returns a dict (the fallback on any LLM failure) — never raises and
    never returns ``None``. The caller merges the result onto a ``KnowledgeItem``.
    """
    fallback = _deterministic_fallback(item_type, normalized)
    if not is_enabled(config):
        return fallback
    text = (normalized.get("text") or "").strip()
    if not text:
        return fallback
    prompt = (
        f"Item type: {item_type}\n"
        f"Title: {normalized.get('title') or ''}\n"
        f"Content:\n{text[:8000]}"
    )
    parsed = _post_json(config, _SYSTEM, prompt)
    if not parsed:
        return fallback
    return _coerce(parsed, fallback)


def _coerce(parsed: dict, fallback: dict) -> dict:
    """Coerce the LLM JSON to the expected field types, falling back per-field."""
    def _strlist(key):
        val = parsed.get(key)
        if not isinstance(val, list):
            return list(fallback.get(key) or [])
        return [str(v) for v in val if isinstance(v, (str, int, float)) and str(v).strip()]

    def _dictlist(key):
        val = parsed.get(key)
        return [v for v in val if isinstance(v, dict)] if isinstance(val, list) else list(fallback.get(key) or [])

    priority = parsed.get("priority")
    if priority not in ("low", "normal", "high"):
        priority = fallback.get("priority", "normal")
    try:
        importance = float(parsed.get("importance"))
        importance = min(1.0, max(0.0, importance))
    except (TypeError, ValueError):
        importance = fallback.get("importance", 0.0)

    people = [p for p in _strlist("people") if p.strip().lower() not in _STOPWORDS]
    return {
        "summary": str(parsed.get("summary") or fallback.get("summary") or "").strip(),
        "topics": _strlist("topics"),
        "action_items": _dictlist("action_items"),
        "deadlines": _dictlist("deadlines"),
        "people": people,
        "orgs": _strlist("orgs"),
        "projects": _strlist("projects"),
        "dates": _strlist("dates"),
        "priority": priority,
        "importance": importance,
        "sentiment": parsed.get("sentiment") if parsed.get("sentiment") in ("positive", "neutral", "negative") else "neutral",
        "follow_up": str(parsed.get("follow_up") or "").strip(),
    }


_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")


def _deterministic_fallback(item_type: str, normalized: dict) -> dict:
    """A useful KnowledgeItem WITHOUT the LLM: title as summary, dates via regex,
    priority/people from the raw provider fields."""
    raw = normalized.get("raw") or {}
    text = normalized.get("text") or ""
    title = normalized.get("title") or ""

    # People from STRUCTURED participants (not free text) — these carry emails and
    # feed entity resolution; drop generic tokens.
    people: list[str] = []
    for participant in _iter_participants(raw):
        label = participant.get("email") or participant.get("name")
        if label and label.strip().lower() not in _STOPWORDS and label not in people:
            people.append(label)

    priority = "normal"
    importance = 0.3
    imp = str(raw.get("importance") or "").lower()
    if imp == "high":
        priority, importance = "high", 0.8
    elif imp == "low":
        priority, importance = "low", 0.1

    dates = sorted(set(_DATE_RE.findall(text)))
    return {
        "summary": (title or text[:200]).strip(),
        "topics": [],
        "action_items": [],
        "deadlines": [],
        "people": people,
        "orgs": [],
        "projects": [],
        "dates": dates,
        "priority": priority,
        "importance": importance,
        "sentiment": "neutral",
        "follow_up": "",
    }


def _iter_participants(raw: dict):
    """Yield ``{name,email}`` dicts from a normalized raw item's structured
    participant fields (mail sender/recipients, event attendees, a contact's own
    identity)."""
    sender = raw.get("from")
    if isinstance(sender, dict):
        yield sender
    for key in ("to", "cc", "attendees", "recipients"):
        for p in raw.get(key) or []:
            if isinstance(p, dict):
                yield p
