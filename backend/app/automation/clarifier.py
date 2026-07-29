"""Clarifying questions for incomplete automation tool calls.

The intent router and optional LLM can often pick the right tool before they
know every required parameter. This module describes the missing details the UI
should ask for before it lets the user preview/run an action.
"""
from __future__ import annotations

from copy import deepcopy
import re


def _q(
    field: str,
    question: str,
    input_type: str = "text",
    placeholder: str = "",
    suggestions: list[str] | None = None,
) -> dict:
    return {
        "field": field,
        "question": question,
        "input_type": input_type,
        "placeholder": placeholder,
        # Example values the UI can render as one-click chips. May be overridden
        # at runtime by context-aware suggestions from the LLM.
        "suggestions": list(suggestions or []),
    }


# Static fallback suggestions for common "what should I call it?" fields, used
# when the LLM does not supply its own context-aware list.
_EVENT_TITLES: list[str] = []
_TASK_TITLES = ["Follow up with client", "Prepare report", "Review pull request", "Send invoice", "Plan sprint"]


QUESTIONS: dict[str, list[dict]] = {
    "gmail_send_message": [
        _q("to", "Who would you like to send it to?", "email_list", "name@example.com"),
        _q("subject", "What should the subject be?", "text", "Deployment update"),
        _q("body", "And what would you like it to say?", "textarea", "Write the message body"),
    ],
    "gmail_create_draft": [
        _q("to", "Who should I address the draft to?", "email_list", "name@example.com"),
        _q("subject", "What should the subject be?", "text", "Deployment update"),
        _q("body", "And what would you like it to say?", "textarea", "Write the message body"),
    ],
    "calendar_create_event": [
        _q("title", "What shall I call it?", "text", "Deployment meeting", _EVENT_TITLES),
        _q("start", "When would you like it — what date and start time?", "datetime"),
        _q("end", "And when should it finish?", "datetime"),
    ],
    "meet_create_meeting": [
        _q("title", "What shall I call the meeting?", "text", "Deployment meeting", _EVENT_TITLES),
        _q("start", "When would you like it — what date and start time?", "datetime"),
        _q("end", "And when should it finish?", "datetime"),
        _q("attendees", "Who would you like to invite?", "email_list", "name@example.com"),
    ],
    "calendar_cancel_event": [
        _q("title", "Which one would you like me to cancel?", "text", "Client meeting", _EVENT_TITLES),
    ],
    "calendar_update_event": [
        _q("title", "Which one would you like me to change?", "text", "Client meeting", _EVENT_TITLES),
        _q("start", "What would you like to change — the time, the date, or where it is?", "datetime"),
    ],
    "calendar_find_free_time": [
        _q("time_min", "From when shall I look?", "datetime"),
        _q("time_max", "And up until when?", "datetime"),
    ],
    "tasks_create_task": [
        _q("title", "What would you like the task to be?", "text", "Follow up on deployment", _TASK_TITLES),
    ],
    "contacts_create_contact": [
        _q("given_name", "What's their first name?", "text", "Alex"),
        _q("phone", "What phone number should I save? (optional)", "text", "98765 43210"),
        _q("email", "What email should I save? (optional)", "text", "alex@example.com"),
    ],
    "maps_search_places": [
        _q("query", "What would you like me to look for?", "text", "cafes near Connaught Place"),
    ],
    "maps_get_directions": [
        _q("origin", "Where would you like to set off from?", "text", "Mumbai Airport"),
        _q("destination", "And where are you heading?", "text", "Gateway of India"),
    ],
    "weather_current": [
        _q("location", "Which place shall I check for you?", "text", "Bengaluru"),
    ],
    "weather_hourly": [
        _q("location", "Which place shall I check for you?", "text", "Bengaluru"),
    ],
    "weather_forecast": [
        _q("location", "Which place would you like the forecast for?", "text", "Bengaluru"),
    ],
}


def _is_blank(value) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _mentions_attendees(instruction: str) -> bool:
    text = (instruction or "").lower()
    return any(word in text for word in (" with ", " invite ", " invited ", " attendee", " email"))


def _mentions_start_time(instruction: str) -> bool:
    text = (instruction or "").lower()
    return bool(re.search(
        r"\b\d{1,2}(:\d{2})?\s*(am|pm)\b|\b([01]?\d|2[0-3]):[0-5]\d\b|"
        r"\b(noon|midnight|morning|afternoon|evening)\b",
        text,
    ))


def _mentions_end_time_or_duration(instruction: str) -> bool:
    text = (instruction or "").lower()
    return bool(re.search(
        r"\b(until|till)\b|\bfor\s+\d+\s*(minutes?|mins?|hours?|hrs?)\b|"
        r"\bhalf[- ]?hour\b|\bone hour\b",
        text,
    ))


def describe(
    tool_name: str,
    params: dict | None,
    instruction: str = "",
    field_suggestions: dict | None = None,
) -> dict:
    """Return missing fields and UI questions for a proposed tool call.

    ``field_suggestions`` (optional) maps a parameter name to a list of example
    values — typically context-aware ones from the LLM. When present for a
    missing field, they override the static fallback suggestions.
    """
    params = params or {}
    field_suggestions = field_suggestions or {}
    questions = deepcopy(QUESTIONS.get(tool_name, []))

    if tool_name == "calendar_create_event" and _mentions_attendees(instruction):
        questions.append(
            _q("attendees", "Who should be invited?", "email_list", "name@example.com")
        )

    force_missing = set()
    if tool_name in ("calendar_create_event", "meet_create_meeting") and not params.get("all_day_date"):
        if not _mentions_start_time(instruction):
            force_missing.add("start")
        if not _mentions_end_time_or_duration(instruction):
            force_missing.add("end")
    if tool_name in ("calendar_create_event", "meet_create_meeting") and _mentions_attendees(instruction):
        attendees = params.get("attendees") or []
        if not attendees or any("@" not in str(item) for item in attendees):
            force_missing.add("attendees")

    missing_questions = [
        q for q in questions
        if _is_blank(params.get(q["field"])) or q["field"] in force_missing
    ]
    # Prefer the LLM's context-aware example values over the static fallbacks.
    for q in missing_questions:
        llm_opts = field_suggestions.get(q["field"])
        if isinstance(llm_opts, list) and llm_opts:
            q["suggestions"] = [str(opt) for opt in llm_opts][:6]
    missing_fields = [q["field"] for q in missing_questions]
    return {
        "complete": len(missing_fields) == 0,
        "missing_fields": missing_fields,
        "questions": missing_questions,
    }
