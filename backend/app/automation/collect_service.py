"""Requirement-collection orchestration for the automation page."""
from __future__ import annotations

import re
from datetime import datetime

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore

from app.automation import (
    calendar_flow,
    conversation_context,
    intent_router,
    intent_schemas,
    llm_extractor,
    location as location_mod,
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
    if tool not in ("tasks_list_tasks", "tasks_create_task"):
        return tool
    if pp.has_service(user, "tasks"):
        return tool
    if not pp.has_service(user, "calendar"):
        return tool
    if _is_google_tasks_specific(message):
        return tool
    return "calendar_list_events"


# An email intent is provider-neutral; the concrete tool is chosen by which
# mailbox is connected. Each pair is (gmail tool, outlook tool).
_EMAIL_TOOL_PAIRS = [
    ("gmail_send_message", "outlook_mail_send_message"),
    ("gmail_search_messages", "outlook_mail_search_messages"),
    ("gmail_list_unread", "outlook_mail_list_unread"),
]
_EMAIL_PAIR_BY_TOOL = {t: pair for pair in _EMAIL_TOOL_PAIRS for t in pair}

_GMAIL_CUES = ("gmail", "google mail", "google account", "via google")
_OUTLOOK_CUES = ("outlook", "microsoft", "office 365", "o365", "via outlook", "hotmail")


def _email_provider_cue(message: str) -> str | None:
    low = (message or "").lower()
    if any(cue in low for cue in _OUTLOOK_CUES):
        return "microsoft"
    if any(cue in low for cue in _GMAIL_CUES):
        return "google"
    return None


def _route_email_by_connection(user, tool: str | None, message: str):
    """Point an email tool at the connected mailbox.

    Returns ``(tool, ask_provider)``. ``ask_provider`` is True only when both
    mailboxes are connected and the message gives no cue -- the caller then asks
    which to use instead of guessing.
    """
    pair = _EMAIL_PAIR_BY_TOOL.get(tool)
    if not pair:
        return tool, False
    gmail_tool, outlook_tool = pair

    gmail_ok = pp.has_service(user, "gmail")
    outlook_ok = pp.has_service(user, "outlook_mail")

    if gmail_ok and outlook_ok:
        cue = _email_provider_cue(message)
        if cue == "microsoft":
            return outlook_tool, False
        if cue == "google":
            return gmail_tool, False
        return tool, True  # ambiguous -> ask
    if outlook_ok:
        return outlook_tool, False
    if gmail_ok:
        return gmail_tool, False
    # Neither connected: honour any explicit cue so the connect prompt names the
    # provider the user actually asked for; otherwise leave the tool unchanged.
    if _email_provider_cue(message) == "microsoft":
        return outlook_tool, False
    return gmail_tool if tool == outlook_tool else tool, False


def _detect_tool(config, message: str, history: str | None = None) -> str | None:
    """Pick the tool for a brand-new request (calendar rules first, then router/LLM)."""
    cal_tool = calendar_flow.classify_calendar_intent(message)
    if cal_tool:
        low = (message or "").lower()
        if cal_tool == "meet_create_meeting" and not any(k in low for k in calendar_flow.MEET_KEYWORDS):
            return "calendar_create_event"
        return cal_tool

    routed = intent_router.route(message)
    tool = routed["suggestions"][0]["tool"] if routed.get("suggestions") else None

    low = (message or "").lower()
    if tool == "meet_create_meeting" and not any(k in low for k in calendar_flow.MEET_KEYWORDS):
        tool = "calendar_create_event"

    if llm_extractor.is_enabled(config):
        llm = llm_extractor.route(config, message, tool_registry.catalog(), history=history)
        if llm and llm.get("tool") and tool_registry.get_spec(llm["tool"]):
            tool = llm["tool"]

    override = calendar_flow.classify_calendar_intent(message)
    if override:
        if override == "meet_create_meeting" and not any(k in low for k in calendar_flow.MEET_KEYWORDS):
            return "calendar_create_event"
        return override

    return tool


def _seed_from_router(message: str, tool: str, schema: intent_schemas.IntentSchema) -> dict:
    routed = intent_router.route(message)
    params = next((s.get("params") or {} for s in routed.get("suggestions", []) if s.get("tool") == tool), {})
    names = {f.name for f in schema.fields}
    return {k: v for k, v in params.items() if k in names and v not in (None, "", [], {})}


def _coerce(schema: intent_schemas.IntentSchema, name: str, value, now) -> object | None:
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
    if input_type == "place_list":
        if isinstance(value, list):
            items = [str(v).strip() for v in value if str(v).strip()]
        elif isinstance(value, str):
            # "A, then B and C via D" -> ["A","B","C","D"]
            items = [p.strip() for p in re.split(r"\s*(?:,|;|\bthen\b|\band\b|\bvia\b)\s*", value) if p.strip()]
        else:
            items = []
        return items or None
    if input_type == "bool":
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in ("true", "yes", "1", "on")
    return value


def _extract(config, schema, collected, asked, message, now, history: str | None = None) -> dict:
    if schema.extractor == "calendar":
        updates = dict(slot_filler.extract_calendar(message, collected, asked, now))
    elif schema.extractor == "calendar_list":
        updates = dict(slot_filler.extract_event_query(message, collected, now))
    elif schema.extractor == "calendar_free":
        updates = dict(slot_filler.extract_calendar_free(message, collected, now))
    elif schema.extractor == "cancel_event":
        updates = dict(slot_filler.extract_cancel_event(message, collected, asked, now))
    elif schema.extractor == "update_event":
        updates = dict(slot_filler.extract_update_event(message, collected, asked, now))
    elif schema.extractor == "none":
        updates = {}
    else:
        updates = dict(slot_filler.extract_generic(message, schema.public_fields(), collected, asked))

    llm = llm_extractor.extract_fields(
        config, schema.intent, schema.public_fields(), collected, asked, message, history=history,
    )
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


def _build_state(intent: str, collected: dict, asked: list, calendar_context: dict) -> dict:
    return calendar_flow.state_with_calendar_context(intent, collected, asked, calendar_context)


def _resolve_event_payload(
    user,
    tool: str,
    collected: dict,
    payload: dict,
    now: datetime,
    calendar_context: dict,
) -> tuple[dict | None, str | None, dict]:
    action = "cancel" if tool == "calendar_cancel_event" else "update"
    merged = {**collected, **payload}
    resolved, error = calendar_flow.resolve_event_by_title(
        user, merged, now, action=action, calendar_context=calendar_context,
    )
    if resolved:
        return {**payload, **resolved}, None, {**collected, **resolved}
    return None, error, collected


# Tools whose location fields can mean "the user's current position". The first
# field is the primary one an implicit "here" fills.
_LOCATION_FIELDS = {
    "maps_get_directions": ("origin", "destination"),
    "maps_distance_matrix": ("origins", "destinations"),
    "maps_reverse_geocode": ("location",),
    "weather_current": ("location",),
    "weather_forecast": ("location",),
}

# Tools where an EMPTY primary field means "here": the query is inherently about
# the user's own position ("where am I").
_HERE_WHEN_BLANK = {"maps_reverse_geocode"}


def _resolve_here(schema, collected: dict, message: str, user_location: dict | None):
    """Substitute 'here'/'my location' with the user's coordinates.

    Returns ``"needs_location"`` when the request references the user's location
    but no coordinates are available, so the caller can prompt for permission.
    Mutates ``collected`` in place otherwise.
    """
    fields = _LOCATION_FIELDS.get(schema.tool)
    if not fields:
        return None

    coords = location_mod.coords_str(user_location)
    primary = fields[0]

    # Fill an implicit "here": either the tool is inherently about the user
    # ("where am I"), or the message says so ("weather near me", "from here").
    if not collected.get(primary) and (
        schema.tool in _HERE_WHEN_BLANK or location_mod.message_implies_here(message)
    ):
        collected[primary] = "here"

    needs_location = False
    for field in fields:
        value = collected.get(field)
        if isinstance(value, list):  # distance_matrix origins/destinations
            resolved = []
            for item in value:
                if location_mod.is_here_token(item):
                    resolved.append(coords) if coords else resolved.append(item)
                    needs_location = needs_location or not coords
                else:
                    resolved.append(item)
            collected[field] = resolved
        elif location_mod.is_here_token(value):
            if coords:
                collected[field] = coords
            else:
                needs_location = True

    return "needs_location" if needs_location else None


def collect(user, config, message: str, state: dict | None, now: datetime | None = None,
            conversation_id: str | None = None, user_location: dict | None = None) -> dict:
    message = (message or "").strip()
    now = now or _now(config)
    state = state or {}
    user_location = location_mod.normalize_user_location(user_location)
    calendar_context = calendar_flow.calendar_context_from_state(state)

    # Per-conversation context (empty when no conversation_id / no history).
    # Scoped to (user, conversation_id) so nothing leaks between conversations.
    history_messages = conversation_context.load_recent_messages(user, conversation_id)
    history_text = conversation_context.build_history_text(history_messages)
    # A reference like "the PDF I uploaded earlier" resolves regardless of
    # whether the turn maps to a tool, so it's surfaced on every reply.
    referenced = conversation_context.resolve_referenced_attachment(message, user, conversation_id)

    carried_schema = intent_schemas.for_intent(state["intent"]) if state.get("intent") else None
    carried_collected = dict(state.get("collected") or {})
    carried_complete = bool(carried_schema and carried_schema.is_complete(carried_collected))

    if carried_schema and not carried_complete:
        schema, collected, asked = carried_schema, carried_collected, list(state.get("asked") or [])
    else:
        tool = _detect_tool(config, message, history=history_text)
        tool = _fallback_tool_for_unconnected_tasks(user, tool, message)
        tool, ask_provider = _route_email_by_connection(user, tool, message)
        if ask_provider:
            return {"matched": False, "reply": "clarify_provider",
                    "message": "You have both Gmail and Outlook connected. Which should I use "
                               "for this email — Gmail or Outlook?",
                    "referenced_attachment": referenced}
        schema = intent_schemas.for_tool(tool) if tool else None
        if schema is None:
            chat = smalltalk.reply(message)
            return {"matched": False, "reply": chat["kind"], "message": chat["message"],
                    "referenced_attachment": referenced}
        same_intent = carried_schema is not None and schema.intent == carried_schema.intent
        if same_intent:
            collected, asked = carried_collected, list(state.get("asked") or [])
        else:
            collected, asked = {}, []
            if schema.extractor not in ("calendar", "none"):
                collected = _seed_from_router(message, tool, schema)
            if schema.tool in ("calendar_cancel_event", "calendar_update_event"):
                collected = calendar_flow.seed_from_calendar_context(
                    collected, calendar_context, schema.tool,
                )

    spec = tool_registry.get_spec(schema.tool)
    connector_key = spec.connector_key if spec else None

    if connector_key and not pp.service_available(config, connector_key):
        return {"matched": False, "reply": "unavailable",
                "message": smalltalk.unavailable_reply(connector_key),
                "referenced_attachment": referenced}

    updates = _extract(config, schema, collected, asked, message, now, history=history_text)
    collected = _merge(collected, updates)

    if _resolve_here(schema, collected, message, user_location) == "needs_location":
        return {"matched": False, "reply": "needs_location",
                "message": "To answer that from your current location, I need to use your "
                           "location. Please allow location access and try again.",
                "referenced_attachment": referenced}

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
        "suggestions": conversation_context.follow_up_suggestions(
            config, schema, history_text, message,
        ),
        "referenced_attachment": referenced,
    }

    if not schema.is_complete(collected):
        questions = schema.questions_for(collected)
        next_asked = [f for q in questions for f in q.get("fields", [q["field"]])]
        ask = llm_extractor.phrase_question(
            config, schema.intent, questions, collected, message, history=history_text,
        )
        base.update({
            "complete": False,
            "missing_fields": [q["field"] for q in questions],
            "questions": questions,
            "ask": ask,
            "state": _build_state(schema.intent, collected, next_asked, calendar_context),
        })
        return base

    payload = schema.compile(collected, now, config.get("DEFAULT_TIMEZONE"))

    if schema.tool in ("calendar_cancel_event", "calendar_update_event"):
        resolved, resolve_error, collected = _resolve_event_payload(
            user, schema.tool, collected, payload, now, calendar_context,
        )
        if resolve_error:
            questions = schema.questions_for(collected)
            base.update({
                "complete": False,
                "missing_fields": [q["field"] for q in questions] or ["title"],
                "questions": questions,
                "message": resolve_error,
                "state": _build_state(
                    schema.intent, collected,
                    [f for q in questions for f in q.get("fields", [q["field"]])],
                    calendar_context,
                ),
            })
            return base
        if resolved:
            payload = resolved

    base.update({
        "complete": True,
        "missing_fields": [],
        "questions": [],
        "payload": payload,
        "state": _build_state(schema.intent, collected, [], calendar_context),
    })
    return base
