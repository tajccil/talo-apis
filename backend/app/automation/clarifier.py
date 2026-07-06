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
_EVENT_TITLES = ["Interview", "Project meeting", "1:1", "Team sync", "Client call", "Doctor appointment"]
_TASK_TITLES = ["Follow up with client", "Prepare report", "Review pull request", "Send invoice", "Plan sprint"]


QUESTIONS: dict[str, list[dict]] = {
    "gmail_send_message": [
        _q("to", "Who should receive the email?", "email_list", "name@example.com"),
        _q("subject", "What subject should I use?", "text", "Deployment update"),
        _q("body", "What should the email say?", "textarea", "Write the message body"),
    ],
    "gmail_create_draft": [
        _q("to", "Who should the draft be addressed to?", "email_list", "name@example.com"),
        _q("subject", "What subject should I use?", "text", "Deployment update"),
        _q("body", "What should the draft say?", "textarea", "Write the message body"),
    ],
    "calendar_create_event": [
        _q("title", "What should the calendar event be called?", "text", "Deployment meeting", _EVENT_TITLES),
        _q("start", "What date and start time should I schedule it for?", "datetime"),
        _q("end", "What date and end time should I use?", "datetime"),
    ],
    "meet_create_meeting": [
        _q("title", "What should the Meet meeting be called?", "text", "Deployment meeting", _EVENT_TITLES),
        _q("start", "What date and start time should I schedule it for?", "datetime"),
        _q("end", "What date and end time should I use?", "datetime"),
        _q("attendees", "Who should be invited?", "email_list", "name@example.com"),
    ],
    "calendar_cancel_event": [
        _q("title", "Which event should I cancel?", "text", "Client meeting", _EVENT_TITLES),
    ],
    "calendar_update_event": [
        _q("title", "Which event should I update?", "text", "Client meeting", _EVENT_TITLES),
        _q("start", "What should I change — new time, date, or location?", "datetime"),
    ],
    "calendar_find_free_time": [
        _q("time_min", "What date and time should the search window start?", "datetime"),
        _q("time_max", "What date and time should the search window end?", "datetime"),
    ],
    "tasks_create_task": [
        _q("title", "What task should I create?", "text", "Follow up on deployment", _TASK_TITLES),
    ],
    "contacts_create_contact": [
        _q("given_name", "What is the contact's first name?", "text", "Alex"),
        _q("email", "What email should I save for this contact?", "text", "alex@example.com"),
    ],
    "maps_search_places": [
        _q("query", "What place or type of place should I search for?", "text", "cafes near Connaught Place"),
    ],
    "maps_get_directions": [
        _q("origin", "Where should the route start?", "text", "Mumbai Airport"),
        _q("destination", "Where should the route end?", "text", "Gateway of India"),
    ],
    "weather_current": [
        _q("location", "Which city or place should I check?", "text", "Bengaluru"),
    ],
    "weather_forecast": [
        _q("location", "Which city or place should I forecast?", "text", "Bengaluru"),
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
