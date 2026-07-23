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

from app.integrations.core.circuit_breaker import CircuitBreaker

log = logging.getLogger(__name__)

_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

# Protect Gemini from a thundering herd during an outage: after several
# consecutive TRANSPORT failures (timeouts/connection errors — the exact failure
# seen in production) the circuit opens and calls fail fast for the cooldown,
# instead of every request burning its full 20s timeout. A CircuitOpenError is
# caught by the same `except Exception` that already degrades to rule-based
# routing, so behavior is unchanged except that we stop hammering a dead endpoint.
# HTTP-error responses (4xx/5xx) are handled by the status-code checks below and
# do NOT trip the breaker (they don't raise), mirroring graph_client's pattern.
_gemini_breaker = CircuitBreaker(fail_max=5, reset_timeout=30.0, name="gemini")

_SYSTEM = (
    "You are the intent-routing brain of an automation assistant. Your FIRST job is to "
    "decide whether the user's request actually needs an external tool at all. Only if it "
    "does, pick the ONE best tool from the catalog and produce its parameters.\n"
    "\n"
    "STEP 1 — Decide whether ANY tool is needed:\n"
    "- Return {\"tool\": null} when the request can be answered WITHOUT an external service — "
    "from the conversation so far, a document the user uploaded, an earlier answer, or ordinary "
    "reasoning/knowledge. Greetings, small talk, 'what can you do', thanks, questions about an "
    "uploaded file, and follow-ups already answerable from context all take {\"tool\": null}.\n"
    "- Only choose a Google Calendar tool when the user asks about THEIR schedule, THEIR meetings, "
    "THEIR calendar, today's or tomorrow's events, or to create / update / delete a calendar event.\n"
    "- Everyday statements of intent to DO an activity at a time or on a repeating schedule ARE "
    "requests to create a calendar event (calendar_create_event). Treat all of these as scheduling: "
    "'I'm planning to go swimming tomorrow', 'I want to go to the gym every Thursday', 'I'm thinking of "
    "playing football every Friday evening', 'I'd like to visit my parents every second Sunday', 'I want "
    "to go shopping once a month', 'every weekday I want to study', 'I want to walk every morning'. Put "
    "the activity in the calendar — use the activity itself as the title and fill "
    "startDate/startTime/recurrence from the day, time or schedule mentioned. Do NOT return null and do "
    "NOT ask whether they want a calendar event; they do.\n"
    "- But if the activity is itself another tool's job — checking the weather ('I want to know the "
    "weather'), reading email ('I'd like to see my emails'), getting directions, or listing tasks — "
    "choose that tool instead of the calendar.\n"
    "- Only choose a Gmail tool when the user EXPLICITLY asks to read, send, draft, reply to, or "
    "manage email. A passing mention of email is not a request to use Gmail.\n"
    "- Only choose another tool (weather, maps, contacts, tasks) when the user explicitly asks for "
    "something that needs it.\n"
    "- When you are UNSURE whether a tool is needed, return {\"tool\": null} rather than guessing — "
    "the assistant will ask the user to clarify. Never invoke a tool just because one exists.\n"
    "\n"
    "STEP 2 — Only when a tool IS needed, choose and fill it:\n"
    "- Respond with JSON ONLY, shaped exactly as: "
    '{"tool": "<tool_name or null>", "params": { ... }, "reason": "<one short sentence>", '
    '"suggestions": {"<param>": ["example", ...]}}.\n'
    "- Pick the ONE best tool. Use only parameter names that appear in that tool's schema. Omit any you cannot infer.\n"
    "- Use ISO 8601 for date-times (e.g. 2026-06-24T10:00:00) and YYYY-MM-DD for all-day dates.\n"
    "- Resolve relative dates ('today', 'tomorrow', 'next monday') against the current date given below.\n"
    "- Even if the user has NOT given every detail (for example a calendar event with no title or no "
    "time), STILL choose the tool that matches their intent and simply omit the parameters you cannot "
    "infer. Do NOT return null merely because details are missing — return null only when NO tool is "
    "needed per STEP 1.\n"
    "- When a useful text parameter is missing (especially a title/summary, a search query, or a "
    "location), add it to \"suggestions\": map that parameter name to 4-6 short, realistic example "
    "values the user could pick from (e.g. for a calendar event title: "
    '["Interview", "Project meeting", "1:1", "Standup", "Client call"]). Tailor them to any context in '
    "the request. Use {} for suggestions when you have nothing useful to offer.\n"
)


_EXTRACT_SYSTEM = (
    "You extract structured fields from a user's message for an automation that is "
    "collecting the details it needs. You are given the intent, the list of fields "
    "(with descriptions), the values already collected, and which fields were just "
    "asked for. Read the NEW message and return EVERY field you can infer from it — "
    "not only the field that was asked.\n"
    "Rules:\n"
    "- Respond with JSON ONLY: an object mapping field names to values. Use {} if you "
    "can infer nothing.\n"
    "- Only use field names from the provided list. Omit fields you cannot infer.\n"
    "- Normalise values: dates as YYYY-MM-DD, times as 24-hour HH:MM, a duration as a "
    "whole number of MINUTES (integer), email lists as an array of addresses.\n"
    "- Resolve relative dates ('today', 'tomorrow', 'next monday') against the current "
    "date given below.\n"
    "- A message like 'tomorrow evening at 4 pm' fills BOTH startDate and startTime. A "
    "lone time when a startTime is already collected is the endTime. 'for 1 hour' is a "
    "duration of 60.\n"
    "- TITLE: derive a concise, Title-Cased title from the ACTIVITY the user describes, even "
    "when they don't explicitly name an event. Strip planning lead-ins ('I want to', 'I'm "
    "planning to', 'I'd like to', 'I need to', 'I'm thinking of') and a leading 'go to the'/'go', "
    "then Title-Case what remains: 'I want to go swimming' -> 'Swimming'; 'I'm planning to visit "
    "London' -> 'Visit London'; 'I need to revise maths' -> 'Revise Maths'; 'I'd like to play "
    "cricket' -> 'Play Cricket'; 'work on my startup' -> 'Work on Startup'; 'go to the gym' -> "
    "'Gym'. Only leave the title unset when there is genuinely no activity (a bare 'schedule "
    "something tomorrow').\n"
    "- RECURRENCE: fill the recurrence fields from natural schedules. 'every Thursday' -> "
    "recurrenceFreq=weekly, recurrenceDaysOfWeek=['thursday']; 'every second/other Sunday' -> "
    "weekly, recurrenceInterval=2, recurrenceDaysOfWeek=['sunday']; 'every fortnight' -> weekly, "
    "recurrenceInterval=2; 'once a month'/'monthly' -> monthly; 'once a week'/'weekly' -> weekly; "
    "'every day'/'daily' -> daily; 'every weekday' -> weekly with recurrenceDaysOfWeek=['monday',"
    "'tuesday','wednesday','thursday','friday']; 'weekends'/'every weekend' -> weekly, "
    "recurrenceDaysOfWeek=['saturday','sunday']; 'every first Monday' -> monthly. Only set "
    "recurrence when the user implies repetition.\n"
    "- PART OF DAY: when the user gives only a part of the day and no clock time, use a sensible "
    "default startTime — 'morning' -> 08:00, 'afternoon' -> 14:00, 'evening' -> 18:00, 'night' -> "
    "20:00. When a recurring activity has no date, set startDate to today's date.\n"
    "- MODIFYING A RECURRING EVENT: when the already-collected details or the conversation show the "
    "event repeats (it has a recurrence / a recurring day) and the user names a weekday to change it "
    "to — 'make it Tuesday', 'actually Tuesday', 'not Thursday, Tuesday instead', 'move it to "
    "Wednesday', 'I'd rather do it on Tuesdays' — set recurrenceDaysOfWeek to the NEW weekday (this "
    "changes the recurring day). Do NOT set startDate for that case; startDate is only for moving a "
    "one-off event to a specific calendar date."
)


_ASK_SYSTEM = (
    "You are the voice of a warm, friendly personal assistant that is collecting the "
    "details it needs before it runs an action for the user. You are given the intent, "
    "the details already collected, and the details still missing. Write ONE short, "
    "friendly, natural follow-up question that asks the user for the missing "
    "detail(s) — and nothing else.\n"
    "Rules:\n"
    '- Respond with JSON ONLY, shaped exactly as: {"question": "<your question>"}.\n'
    "- Write in natural, friendly British English — spelling and idiom (e.g. "
    '"organise", "Whereabouts…?", "How long would you like it to last?", "Who would '
    'you like to invite?"). Sound like a helpful person, never an API or a form.\n'
    "- Ask only for what is missing; never re-ask a detail that is already collected.\n"
    "- If several details are missing, ask for them together in one concise sentence.\n"
    "- Sound conversational and specific to the intent. Do NOT mention internal field "
    "names, JSON, or the word 'field'. Keep it to a single sentence."
)


def is_enabled(config) -> bool:
    """True only when the feature flag is on AND a Gemini key is configured."""
    return bool(config.get("LLM_ASSIST_ENABLED") and config.get("GEMINI_API_KEY"))


def _history_block(history: str | None) -> str:
    """A prompt fragment carrying the conversation so far (empty when none)."""
    history = (history or "").strip()
    if not history:
        return ""
    return f"Conversation so far:\n{history}\n\n"


def phrase_question(config, intent: str, missing: list[dict], collected: dict,
                    message: str, history: str | None = None,
                    now: datetime | None = None) -> str | None:
    """Ask Gemini to phrase ONE natural follow-up question for the missing details.

    ``missing`` is the list of still-missing question descriptors (each with a
    ``field`` and its default ``question`` text). ``history`` is the prior
    conversation transcript (optional) so the question stays in context and
    never re-asks something already answered. Returns the question string, or
    ``None`` on any failure — the caller then falls back to the deterministic
    template questions, so the flow never breaks.
    """
    if not is_enabled(config) or not missing:
        return None
    prompt = (
        f"{_now_context(config, now)}\n\n"
        f"{_history_block(history)}"
        f"Intent: {intent}\n"
        f"Already collected (JSON): {json.dumps(collected or {}, ensure_ascii=False)}\n"
        f"Still missing (JSON): {json.dumps(missing, ensure_ascii=False)}\n\n"
        f"User's latest message: {message}"
    )
    parsed = _post_json(config, _ASK_SYSTEM, prompt)
    if not parsed:
        return None
    question = parsed.get("question")
    return question.strip() if isinstance(question, str) and question.strip() else None


def _fast_model(config) -> str:
    """The low-latency model for the chat's back-to-back structured JSON calls."""
    return config.get("LLM_FAST_MODEL") or config.get("GEMINI_MODEL") or "gemini-2.5-flash"


def _post_json(config, system: str, prompt: str) -> dict | None:
    """Shared Gemini call; returns parsed JSON dict or None on any failure."""
    api_key = config.get("GEMINI_API_KEY")
    model = _fast_model(config)
    timeout = config.get("LLM_TIMEOUT_SECONDS") or 20
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
    }
    try:
        resp = _gemini_breaker.call(
            requests.post, _ENDPOINT.format(model=model), params={"key": api_key}, json=body, timeout=timeout
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("Gemini request failed: %s", exc)
        return None
    if resp.status_code != 200:
        log.warning("Gemini HTTP %s: %s", resp.status_code, resp.text[:400])
        return None
    try:
        data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(text)
    except Exception as exc:  # noqa: BLE001
        log.warning("Gemini returned unparseable output: %s", exc)
        return None
    return parsed if isinstance(parsed, dict) else None


def summarize(config, system: str, prompt: str, *, temperature: float = 0.2) -> str | None:
    """Shared Gemini PROSE call for result-summarisation / reasoning.

    The plain-text sibling of ``_post_json``: reuses the same fast model, circuit
    breaker, and timeout, but asks for prose (no JSON mode). Returns the generated
    text, or ``None`` on any failure (disabled, no key, transport/HTTP error, empty
    output) so every caller keeps a deterministic fallback. This is the SINGLE
    Gemini prose entry point the query pipeline reasons through, so a test can
    make model output deterministic by monkeypatching exactly this function.
    """
    if not is_enabled(config) or not (prompt or "").strip():
        return None
    api_key = config.get("GEMINI_API_KEY")
    model = _fast_model(config)
    timeout = config.get("LLM_TIMEOUT_SECONDS") or 20
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": temperature},
    }
    try:
        resp = _gemini_breaker.call(
            requests.post, _ENDPOINT.format(model=model), params={"key": api_key}, json=body, timeout=timeout
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("Gemini summarize request failed: %s", exc)
        return None
    if resp.status_code != 200:
        log.warning("Gemini summarize HTTP %s: %s", resp.status_code, resp.text[:400])
        return None
    try:
        data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"]
    except Exception as exc:  # noqa: BLE001
        log.warning("Gemini summarize returned unparseable output: %s", exc)
        return None
    text = (text or "").strip()
    return text or None


def extract_fields(config, intent: str, fields: list[dict], collected: dict,
                   asked: list[str], message: str, history: str | None = None,
                   now: datetime | None = None) -> dict | None:
    """Extract any inferable fields from ``message`` for the given intent.

    ``fields`` is a list of ``{"name","question","input_type"}`` descriptors.
    ``history`` is the prior conversation transcript (optional) so references to
    earlier turns resolve. Returns a dict of field -> normalised value, or None
    on any failure.
    """
    if not is_enabled(config) or not (message or "").strip():
        return None
    allowed = {f["name"] for f in fields}
    prompt = (
        f"{_now_context(config, now)}\n\n"
        f"{_history_block(history)}"
        f"Intent: {intent}\n"
        f"Fields (JSON): {json.dumps(fields, ensure_ascii=False)}\n"
        f"Already collected (JSON): {json.dumps(collected or {}, ensure_ascii=False)}\n"
        f"Fields just asked: {json.dumps(asked or [], ensure_ascii=False)}\n\n"
        f"New message: {message}"
    )
    parsed = _post_json(config, _EXTRACT_SYSTEM, prompt)
    if parsed is None:
        return None
    return {k: v for k, v in parsed.items() if k in allowed and v not in (None, "", [], {})}


_SUGGEST_SYSTEM = (
    "You help a user in an ongoing chat with an automation assistant (calendar, "
    "email read-only, tasks, contacts, maps, weather, file uploads). Given the "
    "conversation so far and the user's latest message, propose up to 4 short, "
    "useful follow-up actions the user might want next.\n"
    "Rules:\n"
    '- Respond with JSON ONLY, shaped exactly as: {"suggestions": ["...", "..."]}.\n'
    "- Each suggestion is a short imperative phrase of 2 to 5 words "
    '(e.g. "Show unread emails", "Create a new event").\n'
    "- Stay in the SAME domain as the last action (calendar → calendar only, "
    "email → email only, contacts → contacts only, tasks → tasks only).\n"
    "- EMAIL IS READ-ONLY. Never suggest compose, send, reply, reply all, forward, "
    "archive, delete email, save draft, schedule send, mark unread, or move to folder.\n"
    "- Only suggest actions the assistant can actually run.\n"
    "- Never suggest something already just done.\n"
    '- Return {"suggestions": []} when you have nothing useful to offer.'
)


def suggest(config, history: str | None, message: str) -> list[str] | None:
    """Context-aware follow-up suggestions, or ``None`` on any failure."""
    if not is_enabled(config):
        return None
    history_block = _history_block(history) or "Conversation so far:\n(empty)\n\n"
    prompt = f"{history_block}Latest message: {message}"
    parsed = _post_json(config, _SUGGEST_SYSTEM, prompt)
    if not parsed:
        return None
    items = parsed.get("suggestions")
    if not isinstance(items, list):
        return None
    return [str(x).strip() for x in items if str(x).strip()][:4]


_ANALYZE_SYSTEM = (
    "You split a user's message into one or more DISTINCT automation actions for an "
    "orchestration engine, each of which will be routed to its own tool later.\n"
    "Rules:\n"
    "- Respond with JSON ONLY, shaped exactly as: "
    '{"tasks": [{"summary": "<one action, imperative, self-contained>", '
    '"entities": {...}}, ...]}.\n'
    "- If the message describes only ONE action, return a single-item array.\n"
    "- Each task's \"summary\" must be a complete, self-contained instruction — carry over "
    "any shared context (e.g. the meeting title, the date) into EVERY task's summary, since "
    "each one is later interpreted independently, without seeing the others.\n"
    "- \"entities\" uses ONLY these canonical keys, when the task's summary supplies them: "
    "title, startDate, startTime, endTime, duration, location, attendees, to, subject, body, "
    "content, query, notes. Use YYYY-MM-DD for dates, 24-hour HH:MM for times, an integer "
    "number of minutes for duration, and an array of email addresses for attendees/to.\n"
    "- Resolve relative dates ('tomorrow', 'next monday') against the current date given below.\n"
    "- Order the tasks array in a sensible reading/execution order, but do not otherwise worry "
    "about dependencies between them — that is handled separately.\n"
    "- Only split into multiple tasks when the message names genuinely distinct actions "
    "(e.g. 'create a meeting AND email the agenda' is two; 'create a meeting tomorrow at 4pm' "
    "is one)."
)


def analyze_intents(config, message: str, history: str | None = None) -> list[dict] | None:
    """Split one message into N distinct sub-task descriptors, or ``None``.

    Each item is ``{"summary": str, "entities": dict}``. Returns ``None`` when
    LLM assist is off/unavailable, on any failure, or when the message is
    empty — callers treat that identically to "exactly one task" (the existing
    single-intent ``collect()`` flow), so multi-task orchestration is a strict
    superset of today's behavior, never a regression.
    """
    if not is_enabled(config) or not (message or "").strip():
        return None
    prompt = f"{_now_context(config)}\n\n{_history_block(history)}User request: {message}"
    parsed = _post_json(config, _ANALYZE_SYSTEM, prompt)
    if not parsed:
        return None
    tasks = parsed.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        return None
    out = []
    for item in tasks:
        if isinstance(item, dict) and str(item.get("summary") or "").strip():
            entities = item.get("entities")
            out.append({
                "summary": str(item["summary"]).strip(),
                "entities": entities if isinstance(entities, dict) else {},
            })
    return out or None


# --- reasoning layer (shared by every tool via reasoning.py) ---------------
#
# These two calls are the LLM half of the reasoning layer. They deliberately
# live here (alongside route/extract/analyze) so ALL Gemini prompting stays in
# one module; the deterministic fallbacks and the public API that decides when
# to trust which live in ``reasoning.py``. Both return ``None`` on any failure
# (key off, network, unparseable) so the caller degrades to rules, exactly like
# every other function in this file.

_INQUIRY_SYSTEM = (
    "You classify what KIND of question a user is asking a personal-assistant app that "
    "connects to Google and Microsoft accounts (Gmail, Google/Outlook Calendar, Google "
    "Tasks / Microsoft To Do, Contacts, OneNote, Microsoft Teams, Maps, Weather).\n"
    "Return JSON ONLY: {\"kind\": \"connection\"|\"capability\"|\"data\"|\"other\"}.\n"
    "- \"connection\": the user is asking WHETHER an account/integration is connected, "
    "linked, set up, or accessible — e.g. 'Do I have Teams?', 'Is my Outlook calendar "
    "connected?', 'Which accounts have I linked?', 'Can you access my Gmail?', 'Do I have "
    "Teams calendar?'. The user wants to know about the CONNECTION, not to see data.\n"
    "- \"capability\": the user is asking what the assistant can DO in general — 'what can "
    "you do', 'help', 'what are you'.\n"
    "- \"data\": the user wants their actual data or an action — 'what's on my calendar "
    "today', 'show my unread email', 'schedule a meeting', 'any meetings tomorrow'. Anything "
    "naming a time, or asking to see/list/create/send something, is data.\n"
    "- \"other\": greetings, small talk, or anything else.\n"
    "When unsure between connection and data, prefer \"data\" — only pick \"connection\" when "
    "the question is genuinely about whether something is linked/available."
)


def classify_inquiry(config, message: str, history: str | None = None) -> str | None:
    """Classify a message as a connection/capability/data/other inquiry.

    Returns one of those four strings, or ``None`` on any failure so the caller
    falls back to the deterministic classifier in ``reasoning.py``.
    """
    if not is_enabled(config) or not (message or "").strip():
        return None
    prompt = f"{_history_block(history)}User message: {message}"
    parsed = _post_json(config, _INQUIRY_SYSTEM, prompt)
    if not parsed:
        return None
    kind = parsed.get("kind")
    return kind if kind in ("connection", "capability", "data", "other") else None


_FOLLOWUP_SYSTEM = (
    "The assistant is in the middle of an ongoing task and is WAITING for one specific "
    "piece of information from the user (a pending question). Interpret the user's latest "
    "reply IN THAT CONTEXT and say what they are doing.\n"
    "You are given the task's intent, what has already been collected, which field(s) were "
    "just asked for, and (optionally) a numbered list of candidates the user was asked to "
    "pick from.\n"
    "Return JSON ONLY, shaped exactly as: "
    "{\"kind\": \"slot_value\"|\"correction\"|\"confirmation\"|\"selection\"|\"cancellation\""
    "|\"new_intent\"|\"unclear\", \"value\": <string or null>, \"index\": <integer or null>, "
    "\"confirm\": <true|false|null>}.\n"
    "Rules:\n"
    "- \"slot_value\": a normal answer supplying the asked-for detail. Put the CLEAN answer in "
    "\"value\" (e.g. reply 'tomorrow at 3pm' -> value 'tomorrow at 3pm').\n"
    "- \"correction\": the user is fixing/replacing a value, usually with conversational "
    "framing — 'I said Jagan', 'I meant tomorrow', 'no, 3 PM', 'actually Taj', 'change it to "
    "the Interview'. Put ONLY the corrected content in \"value\" (e.g. 'I said Jagan' -> "
    "'Jagan'; 'no, 3 PM' -> '3 PM'; 'actually Taj' -> 'Taj'). Strip the framing words.\n"
    "- \"selection\": the user is picking from the candidate list — 'first one', 'the second', "
    "'him', 'that one'. Put the 0-based position in \"index\" (first -> 0).\n"
    "- \"confirmation\": a yes/no about proceeding. Set \"confirm\" true for yes, false for no.\n"
    "- \"cancellation\": the user is abandoning the whole task — 'cancel', 'forget it', 'stop'. "
    "(A plain 'no' answering 'anyone else?' is confirmation with confirm=false, NOT "
    "cancellation.)\n"
    "- \"new_intent\": the reply is a DIFFERENT request, unrelated to the pending question "
    "(e.g. asked for an email address, user asks 'what's on my calendar today?'). ALSO use "
    "new_intent when the user asks something outside this assistant's capabilities "
    "(general knowledge, definitions like 'what is a traffic alert?', jokes) — never treat "
    "those as slot answers.\n"
    "- \"unclear\": none of the above.\n"
    "Set fields you don't use to null."
)


def interpret_followup(config, message: str, *, intent: str, collected: dict,
                       asked: list, candidates: list | None = None,
                       history: str | None = None, now: datetime | None = None) -> dict | None:
    """Interpret a reply while a workflow is awaiting input. Returns the verdict
    dict, or ``None`` on any failure (caller falls back to deterministic rules)."""
    if not is_enabled(config) or not (message or "").strip():
        return None
    cand_block = ""
    if candidates:
        lines = [f"{i}. {c}" for i, c in enumerate(candidates, start=1)]
        cand_block = "Candidates the user was asked to pick from:\n" + "\n".join(lines) + "\n\n"
    prompt = (
        f"{_now_context(config, now)}\n\n"
        f"{_history_block(history)}"
        f"Task intent: {intent}\n"
        f"Already collected (JSON): {json.dumps(collected or {}, ensure_ascii=False)}\n"
        f"Field(s) just asked: {json.dumps(asked or [], ensure_ascii=False)}\n\n"
        f"{cand_block}"
        f"User's latest reply: {message}"
    )
    parsed = _post_json(config, _FOLLOWUP_SYSTEM, prompt)
    if not parsed:
        return None
    kind = parsed.get("kind")
    if kind not in ("slot_value", "correction", "confirmation", "selection",
                    "cancellation", "new_intent", "unclear"):
        return None
    value = parsed.get("value")
    index = parsed.get("index")
    return {
        "kind": kind,
        "value": value.strip() if isinstance(value, str) and value.strip() else None,
        "index": index if isinstance(index, int) else None,
        "confirm": parsed.get("confirm") if isinstance(parsed.get("confirm"), bool) else None,
    }


def _now_context(config, now: datetime | None = None) -> str:
    """Render the "current date/time" prompt line.

    Callers that already resolved ``now`` for THIS request (collect_service,
    working off the client's real timezone — see ``collect_service._now``)
    pass it in directly, so the LLM's idea of "today"/"now" can never drift
    from the deterministic past-time check run on the same request. Falls
    back to the server's ``DEFAULT_TIMEZONE`` only when no ``now`` is given
    (callers with no per-request timezone, e.g. the orchestrator).
    """
    if now is not None:
        tzinfo = getattr(now, "tzinfo", None)
        tz_name = tzinfo.key if ZoneInfo is not None and isinstance(tzinfo, ZoneInfo) else "local"
        return (
            f"Current date/time: {now.strftime('%Y-%m-%d %H:%M')} "
            f"({now.strftime('%A')}), timezone {tz_name}."
        )
    tz_name = config.get("DEFAULT_TIMEZONE") or "UTC"
    resolved = None
    if ZoneInfo is not None:
        try:
            resolved = datetime.now(ZoneInfo(tz_name))
        except Exception:
            resolved = None
    if resolved is None:
        resolved = datetime.now()
        tz_name = "local"
    return (
        f"Current date/time: {resolved.strftime('%Y-%m-%d %H:%M')} "
        f"({resolved.strftime('%A')}), timezone {tz_name}."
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


def route(config, instruction: str, catalog, history: str | None = None,
          now: datetime | None = None) -> dict | None:
    """Ask Gemini to choose a tool and fill its parameters.

    ``history`` is the prior conversation transcript (optional) so the model can
    interpret the request in context. Returns
    ``{"tool": str|None, "params": dict, "reason": str}`` on success, or ``None``
    on any failure (caller falls back to the rule-based router).
    """
    instruction = (instruction or "").strip()
    if not instruction:
        return None

    api_key = config.get("GEMINI_API_KEY")
    model = _fast_model(config)  # tool routing is latency-critical -> fast tier
    timeout = config.get("LLM_TIMEOUT_SECONDS") or 20

    prompt = (
        f"{_now_context(config, now)}\n\n"
        f"{_history_block(history)}"
        f"Available tools (JSON):\n{json.dumps(_catalog_for_prompt(catalog), ensure_ascii=False)}\n\n"
        f"User request: {instruction}"
    )
    body = {
        "systemInstruction": {"parts": [{"text": _SYSTEM}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
    }

    try:
        resp = _gemini_breaker.call(
            requests.post,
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
    suggestions = parsed.get("suggestions")
    return {
        "tool": parsed.get("tool"),
        "params": params if isinstance(params, dict) else {},
        "reason": parsed.get("reason", ""),
        "suggestions": suggestions if isinstance(suggestions, dict) else {},
    }
