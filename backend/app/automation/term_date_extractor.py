"""Extract school term dates from an uploaded PDF/photo via Gemini (US-E8-API-1).

A parent uploads a school calendar (PDF or image) in chat; this reads the file
bytes inline (base64) and asks Gemini to return the term/holiday date ranges as
structured JSON. It is the accuracy-sensitive core of Epic E8, so it only ever
*extracts* — nothing is persisted here; the caller hands the candidates back to
the user to confirm (and optionally edit) before anything is saved.

Design mirrors the two proven Gemini clients in this codebase so behaviour is
consistent and no new SDK/dependency is introduced:
- the inline multimodal request shape of ``attachment_qa.answer`` (a PDF/image
  ``inline_data`` part alongside the text prompt), and
- the structured-JSON, circuit-breaker, **never-raise / return-None** contract of
  ``llm_extractor._post_json``.

Feature-gated on the Gemini key (``is_enabled``); on ANY failure (feature off,
unsupported type, network error, non-200, timeout, unparseable/non-JSON output)
it returns ``None`` so the caller can fall back to manual entry gracefully — it
never raises, and it never returns half-parsed data.
"""
from __future__ import annotations

import base64
import json
import logging

import requests

from app.automation import llm_extractor
from app.integrations.core.circuit_breaker import CircuitBreaker

log = logging.getLogger(__name__)

_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

# Content types Gemini can read directly as inline data (matches attachment_qa).
SUPPORTED_TYPES = {"application/pdf", "image/jpeg", "image/png"}

# Its own breaker (separate from the chat router's) so a term-date extraction
# outage can't trip the chat's routing breaker or vice-versa.
_breaker = CircuitBreaker(fail_max=5, reset_timeout=30.0, name="gemini-term-dates")

_SYSTEM = (
    "You extract SCHOOL TERM AND HOLIDAY DATES from a document (a PDF or an image of a "
    "school calendar/newsletter). Return ONLY JSON in exactly this shape:\n"
    '{"candidates": [{"label": "Autumn Term", "start_date": "YYYY-MM-DD", "end_date": "YYYY-MM-DD"}]}\n'
    "Rules:\n"
    "- One object per distinct term or holiday range you can identify (e.g. \"Autumn Term\", "
    "\"October Half Term\", \"Christmas Holidays\", \"Spring Term\").\n"
    "- start_date and end_date MUST be full ISO calendar dates (YYYY-MM-DD). If the document "
    "shows a day and month but no year, infer the correct academic year from the surrounding "
    "context; if you genuinely cannot determine a full, valid date, OMIT that entry.\n"
    "- Never guess or fabricate. If the document contains no usable term dates, return "
    '{"candidates": []}.\n'
    "- Output JSON only — no prose, no markdown, no code fences."
)


def _normalise_mime(mime_type: str) -> str:
    return (mime_type or "").split(";")[0].strip().lower()


def is_supported_type(mime_type: str) -> bool:
    return _normalise_mime(mime_type) in SUPPORTED_TYPES


def extract_term_dates(config, file_bytes: bytes, mime_type: str) -> dict | None:
    """Return ``{"candidates": [...]}`` extracted from the file, or ``None``.

    ``None`` is returned for every failure mode (feature disabled, unsupported
    mime type, empty bytes, network/timeout error, non-200, or unparseable / non
    -JSON output). The dict, when returned, always has a list under ``candidates``
    (possibly empty); the caller still validates each candidate's fields.
    """
    if not llm_extractor.is_enabled(config):
        return None
    mime = _normalise_mime(mime_type)
    if mime not in SUPPORTED_TYPES:
        return None
    if not file_bytes:
        return None

    api_key = config.get("GEMINI_API_KEY")
    # A multimodal file read (especially a multi-page PDF) is slower than a text
    # prompt, so use the capable model and give it room. Floor of 30s honours the
    # NFR "Gemini calls: 30s timeout"; a larger configured value is respected.
    model = config.get("GEMINI_MODEL") or "gemini-2.5-pro"
    timeout = max(int(config.get("LLM_TIMEOUT_SECONDS") or 30), 30)

    parts = [
        {"inline_data": {"mime_type": mime, "data": base64.b64encode(file_bytes).decode("ascii")}},
        {"text": "Extract the school term and holiday dates from this document."},
    ]
    body = {
        "systemInstruction": {"parts": [{"text": _SYSTEM}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
    }
    try:
        resp = _breaker.call(
            requests.post, _ENDPOINT.format(model=model),
            params={"key": api_key}, json=body, timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001 — never raise; degrade to manual entry
        log.warning("Term-date extraction request failed: %s", exc)
        return None
    if resp.status_code != 200:
        log.warning("Term-date extraction HTTP %s: %s", resp.status_code, resp.text[:400])
        return None
    try:
        data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(text)
    except Exception as exc:  # noqa: BLE001
        log.warning("Term-date extraction returned unparseable output: %s", exc)
        return None
    if not isinstance(parsed, dict):
        return None
    candidates = parsed.get("candidates")
    if not isinstance(candidates, list):
        candidates = []
    return {"candidates": candidates}
