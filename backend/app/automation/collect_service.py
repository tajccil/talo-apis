"""Requirement-collection orchestration for the automation page.

One entry point, :func:`collect`, drives the whole "type once, fill the gaps,
then approve" flow:

1. On the first message it detects the intent (which tool/function to call).
2. It extracts *every* field it can from the message — deterministically, and
   with the LLM layered on top when configured — and merges them into a single
   ``collected`` state object.
3. It recomputes which required fields are still missing and returns questions
   for only those.
4. Once nothing is missing it compiles the final tool payload and hands back an
   approval preview; the action itself runs only when the user approves it
   through the existing ``/execute`` (read) or ``/approve`` (write) endpoints.

The caller passes the previous ``state`` back in verbatim each turn, so every
reply is re-parsed against the accumulated context — a date already known is
never asked for again.
"""
from __future__ import annotations

from datetime import datetime

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore

from app.automation import (
    intent_router,
    intent_schemas,
    llm_extractor,
    slot_filler,
    smalltalk,
    tool_registry,
)
from app.integrations.core import permission_policy as pp
from app.integrations.core import scope_registry


def _now(config) -> datetime:
    tz_name = config.get("DEFAULT_TIMEZONE") or "UTC"
    if ZoneInfo is not None:
        try:
            return datetime.now(ZoneInfo(tz_name))
        except Exception:
            pass
    return datetime.now()


# Words that signal the user actually wants a Google Meet video meeting rather
# than a plain calendar event (the word "meeting" alone does not — it is most
# often just part of an event title like "client meeting").
_MEET_KEYWORDS = ("google meet", "meet link", "video call", "video meeting",
                  "video conference", "hangout", "zoom", "conference call")

# Phrases that clearly mean Google Tasks (the app), not "things on my schedule".
_GOOGLE_TASKS_CUES = (
    "my tasks", "my task", "google tasks", "google task",
    "task list", "todo list", "to-do list", "to do list",
    "list tasks", "list task", "show tasks", "show task",
    "create task", "add task", "complete task", "mark task",
)


def _is_google_tasks_specific(message: str) -> bool:
    low = (message or "").lower()
    return any(cue in low for cue in _GOOGLE_TASKS_CUES)


def _fallback_tool_for_unconnected_tasks(user, tool: str | None, message: str) -> str | None:
    """When only Calendar is linked, ambiguous "tasks" queries mean the schedule."""
    if tool not in ("tasks_list_tasks", "tasks_create_task"):
        return tool
    if pp.has_service(user, "tasks"):
        return tool
    if not pp.has_service(user, "calendar"):
        return tool
    if _is_google_tasks_specific(message):
        return tool
    return "calendar_list_events"


def _detect_tool(config, message: str) -> str | None:
    """Pick the tool for a brand-new request (LLM when available, else rules)."""
    routed = intent_router.route(message)
    tool = routed["suggestions"][0]["tool"] if routed.get("suggestions") else None

    # Rule-based default: a "meeting" without an explicit video-meeting cue is a
    # calendar event, not a Meet meeting (which would needlessly require attendees).
    low = (message or "").lower()
    if tool == "meet_create_meeting" and not any(k in low for k in _MEET_KEYWORDS):
        tool = "calendar_create_event"

    if llm_extractor.is_enabled(config):
        llm = llm_extractor.route(config, message, tool_registry.catalog())
        if llm and llm.get("tool") and tool_registry.get_spec(llm["tool"]):
            tool = llm["tool"]
    return tool


def _seed_from_router(message: str, tool: str, schema: intent_schemas.IntentSchema) -> dict:
    routed = intent_router.route(message)
    params = next((s.get("params") or {} for s in routed.get("suggestions", []) if s.get("tool") == tool), {})
    names = {f.name for f in schema.fields}
    return {k: v for k, v in params.items() if k in names and v not in (None, "", [], {})}


def _coerce(schema: intent_schemas.IntentSchema, name: str, value, now) -> object | None:
    """Validate/normalise an LLM-supplied value to this field's expected shape."""
    field = schema.field(name)
    input_type = field.input_type if field else "text"
    if name in ("startDate", "endDate"):
        return slot_filler.resolve_date(value, now)
    if name in ("startTime", "endTime"):
        return slot_filler.parse_time(str(value))
    if name == "duration":
        if isinstance(value, (int, float)):
            return int(value) or None
        return slot_filler.parse_duration(str(value))
    if input_type == "email_list":
        if isinstance(value, str):
            return slot_filler.find_emails(value) or [value] if "@" in value else None
        return [str(v) for v in value] if isinstance(value, list) else None
    return value


def _extract(config, schema, collected, asked, message, now) -> dict:
    if schema.extractor == "calendar":
        updates = dict(slot_filler.extract_calendar(message, collected, asked, now))
    elif schema.extractor == "calendar_list":
        updates = dict(slot_filler.extract_event_query(message, collected, now))
    else:
        updates = dict(slot_filler.extract_generic(message, schema.public_fields(), collected, asked))

    llm = llm_extractor.extract_fields(config, schema.intent, schema.public_fields(), collected, asked, message)
    if llm:
        for name, value in llm.items():
            coerced = _coerce(schema, name, value, now)
            if coerced not in (None, "", [], {}):
                updates[name] = coerced
    return updates


def _merge(collected: dict, updates: dict) -> dict:
    out = dict(collected or {})
    for k, v in (updates or {}).items():
        if v not in (None, "", [], {}):
            out[k] = v
    return out


def collect(user, config, message: str, state: dict | None, now: datetime | None = None) -> dict:
    message = (message or "").strip()
    now = now or _now(config)
    state = state or {}

    # Was a previous request still being collected? Only an *unfinished* request
    # stays locked to its intent — a finished one (e.g. a mail fetch that already
    # ran) must not swallow the next, unrelated message.
    carried_schema = intent_schemas.for_intent(state["intent"]) if state.get("intent") else None
    carried_collected = dict(state.get("collected") or {})
    carried_complete = bool(carried_schema and carried_schema.is_complete(carried_collected))

    if carried_schema and not carried_complete:
        # Mid-collection: this message answers the pending question, so keep the
        # same intent. (We deliberately don't re-classify here — a short slot
        # answer like a title "hi team" must not be mistaken for a new request.)
        schema, collected, asked = carried_schema, carried_collected, list(state.get("asked") or [])
    else:
        # Fresh, or the carried request already completed: re-read the message so
        # a new request switches intent and small talk gets a conversational reply.
        tool = _detect_tool(config, message)
        tool = _fallback_tool_for_unconnected_tasks(user, tool, message)
        schema = intent_schemas.for_tool(tool) if tool else None
        if schema is None:
            # No tool matched: answer greetings/thanks/"what can you do" like a
            # normal chatbot, and refuse anything off-topic in a friendly way
            # while pointing at what the assistant can actually do.
            chat = smalltalk.reply(message)
            return {"matched": False, "reply": chat["kind"], "message": chat["message"]}
        same_intent = carried_schema is not None and schema.intent == carried_schema.intent
        if same_intent:
            # A genuine refinement of the same completed request ("only unread").
            collected, asked = carried_collected, list(state.get("asked") or [])
        else:
            # A different request: start clean. Seed simple (non-calendar) intents
            # from the rule-based router so first reads like "weather in Paris" or
            # "directions from A to B" work even without the LLM.
            collected, asked = {}, []
            if schema.extractor != "calendar":
                collected = _seed_from_router(message, tool, schema)

    spec = tool_registry.get_spec(schema.tool)
    connector_key = spec.connector_key if spec else None

    # A matched tool whose server-side capability isn't configured (e.g. Maps or
    # Weather with no GOOGLE_MAPS_API_KEY) can't run at all. Bail out here with a
    # friendly note about what IS available, rather than collecting details for a
    # dead end or surfacing a raw "not configured" error at execution time.
    if connector_key and not pp.service_available(config, connector_key):
        return {"matched": False, "reply": "unavailable",
                "message": smalltalk.unavailable_reply(connector_key)}

    updates = _extract(config, schema, collected, asked, message, now)
    collected = _merge(collected, updates)

    svc = scope_registry.get_service(connector_key) if connector_key else None
    base = {
        "matched": True,
        "intent": schema.intent,
        "action": schema.intent,
        "tool": schema.tool,
        "function": schema.tool,
        "mode": schema.mode,
        "collected": collected,
        "connector": connector_key,
        "service_label": svc.label if svc else None,
        "connected": pp.has_service(user, connector_key) if connector_key else True,
    }

    if not schema.is_complete(collected):
        questions = schema.questions_for(collected)
        next_asked = [f for q in questions for f in q.get("fields", [q["field"]])]
        # Let Gemini phrase the follow-up question naturally when available; the
        # deterministic `questions` array stays as the fallback + suggestion chips.
        ask = llm_extractor.phrase_question(config, schema.intent, questions, collected, message)
        base.update({
            "complete": False,
            "missing_fields": [q["field"] for q in questions],
            "questions": questions,
            "ask": ask,
            "state": {"intent": schema.intent, "collected": collected, "asked": next_asked},
        })
        return base

    payload = schema.compile(collected, now, config.get("DEFAULT_TIMEZONE"))
    base.update({
        "complete": True,
        "missing_fields": [],
        "questions": [],
        "payload": payload,
        "state": {"intent": schema.intent, "collected": collected, "asked": []},
    })
    return base
