"""LLM-assisted intent extraction (provider: Google Gemini).

Turns a natural-language instruction into a concrete tool call + parameters,
using the tool catalog's JSON schemas as the menu. This is the optional,
key-gated upgrade to the deterministic ``intent_router``: when a Gemini API key
is configured, ``interpret()`` uses this to choose a tool and pre-fill its
parameters; otherwise it falls back to the rule-based router.

Design guarantees:
- **Never breaks the flow.** Every failure (no key, bad model name, network
  error, malformed JSON) is logged and returns ``None`` so ``interpret()`` falls
  back to keyword routing.
- **No secrets to the browser.** The API key is read from config and sent only
  to Google's endpoint.
- **No new privileges.** The model only *proposes* a tool + params; the existing
  preview -> approve policy still gates every write action.

Uses the REST API via ``requests`` (already a dependency) — no extra SDK.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime

try:  # stdlib on 3.9+, but tz data may be absent on minimal images
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore

import requests

log = logging.getLogger(__name__)

_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

_SYSTEM = (
    "You convert a user's natural-language request into a single tool call for an "
    "automation platform. You are given a catalog of tools, each with a JSON parameter "
    "schema. Pick the ONE best tool and produce its parameters.\n"
    "Rules:\n"
    "- Respond with JSON ONLY, shaped exactly as: "
    '{"tool": "<tool_name or null>", "params": { ... }, "reason": "<one short sentence>"}.\n'
    "- Use only parameter names that appear in the chosen tool's schema. Omit any you cannot infer.\n"
    "- Use ISO 8601 for date-times (e.g. 2026-06-24T10:00:00) and YYYY-MM-DD for all-day dates.\n"
    "- Resolve relative dates ('today', 'tomorrow', 'next monday') against the current date given below.\n"
    "- If no tool is a good fit, return {\"tool\": null, \"params\": {}}.\n"
)


def is_enabled(config) -> bool:
    """True only when the feature flag is on AND a Gemini key is configured."""
    return bool(config.get("LLM_ASSIST_ENABLED") and config.get("GEMINI_API_KEY"))


def _now_context(config) -> str:
    tz_name = config.get("DEFAULT_TIMEZONE") or "UTC"
    now = None
    if ZoneInfo is not None:
        try:
            now = datetime.now(ZoneInfo(tz_name))
        except Exception:
            now = None
    if now is None:
        now = datetime.now()
        tz_name = "local"
    return (
        f"Current date/time: {now.strftime('%Y-%m-%d %H:%M')} "
        f"({now.strftime('%A')}), timezone {tz_name}."
    )


def _catalog_for_prompt(catalog) -> list[dict]:
    items = []
    for spec in catalog:
        items.append(
            {
                "tool": spec.name,
                "mode": spec.mode,
                "description": spec.description,
                "params": (spec.input_schema or {}).get("properties", {}),
            }
        )
    return items


def route(config, instruction: str, catalog) -> dict | None:
    """Ask Gemini to choose a tool and fill its parameters.

    Returns ``{"tool": str|None, "params": dict, "reason": str}`` on success, or
    ``None`` on any failure (caller falls back to the rule-based router).
    """
    instruction = (instruction or "").strip()
    if not instruction:
        return None

    api_key = config.get("GEMINI_API_KEY")
    model = config.get("GEMINI_MODEL") or "gemini-2.5-pro"
    timeout = config.get("LLM_TIMEOUT_SECONDS") or 20

    prompt = (
        f"{_now_context(config)}\n\n"
        f"Available tools (JSON):\n{json.dumps(_catalog_for_prompt(catalog), ensure_ascii=False)}\n\n"
        f"User request: {instruction}"
    )
    body = {
        "systemInstruction": {"parts": [{"text": _SYSTEM}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
    }

    try:
        resp = requests.post(
            _ENDPOINT.format(model=model),
            params={"key": api_key},
            json=body,
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001 - assist must never break interpret
        log.warning("Gemini LLM assist request failed: %s", exc)
        return None

    if resp.status_code != 200:
        # Surface the model/key error in the server log so it's debuggable.
        log.warning("Gemini LLM assist HTTP %s: %s", resp.status_code, resp.text[:400])
        return None

    try:
        data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(text)
    except Exception as exc:  # noqa: BLE001
        log.warning("Gemini LLM assist returned unparseable output: %s", exc)
        return None

    if not isinstance(parsed, dict):
        return None
    params = parsed.get("params")
    return {
        "tool": parsed.get("tool"),
        "params": params if isinstance(params, dict) else {},
        "reason": parsed.get("reason", ""),
    }
