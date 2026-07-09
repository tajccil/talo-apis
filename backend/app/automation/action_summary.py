"""Plain-English "here's what I just did" sentences for completed write actions.

The chat never shows a raw payload back to the user, so every write intent gets a
sentence built from the compiled payload (and, where it adds something the user
cannot otherwise see, the API result — e.g. the Meet link). Owning this in the
backend keeps every client — this repo's React page, the MCP server, any other
frontend — saying the same thing.

``describe`` returns ``None`` for an intent it does not know, letting the caller
fall back to its own wording rather than print something wrong.
"""
from __future__ import annotations

from datetime import datetime


def _parse(iso) -> datetime | None:
    try:
        return datetime.fromisoformat(str(iso))
    except (ValueError, TypeError):
        return None


def _clock(dt: datetime) -> str:
    hour = dt.hour % 12 or 12
    return f"{hour}:{dt.minute:02d} {'am' if dt.hour < 12 else 'pm'}"


def _day(dt: datetime) -> str:
    return f"{dt.strftime('%A')}, {dt.day} {dt.strftime('%B')}"


def _when(start_iso, end_iso=None) -> str:
    """"on Friday, 10 July from 4:00 pm to 5:00 pm" (empty when unparseable)."""
    start = _parse(start_iso)
    if start is None:
        return ""
    end = _parse(end_iso) if end_iso else None
    if end is None:
        return f"on {_day(start)} at {_clock(start)}"
    if end.date() == start.date():
        return f"on {_day(start)} from {_clock(start)} to {_clock(end)}"
    return f"from {_day(start)} at {_clock(start)} to {_day(end)} at {_clock(end)}"


def _join(names: list[str]) -> str:
    names = [str(n) for n in names if n]
    if len(names) <= 1:
        return names[0] if names else ""
    return f"{', '.join(names[:-1])} and {names[-1]}"


def _quote(value) -> str:
    return f"“{value}”" if value else "(untitled)"


def _recipients(value) -> str:
    if isinstance(value, list):
        return _join(value)
    return str(value) if value else ""


def _sentence(*parts: str) -> str:
    """Join the non-empty clauses with single spaces and end with a period."""
    return " ".join(p for p in parts if p).rstrip(" .") + "."


def _calendar_event(payload: dict) -> str:
    when = _when(payload.get("start"), payload.get("end"))
    guests = _join(payload.get("attendees") or [])
    return _sentence(
        f"Added a calendar event {_quote(payload.get('title'))}",
        when,
        f"with {guests}" if guests else "",
    )


def _meeting(payload: dict, result: dict) -> str:
    when = _when(payload.get("start"), payload.get("end"))
    guests = _join(result.get("attendees") or payload.get("attendees") or [])
    text = _sentence(
        f"Added a Google Meet {_quote(payload.get('title'))}",
        when,
        f"with {guests}" if guests else "",
    )
    link = result.get("meeting_url")
    return f"{text} Everyone invited has the link: {link}" if link else text


def _reminder(payload: dict) -> str:
    # The end is the event's 15-minute tail, not something the user asked for —
    # a reminder is a moment, so only the start is worth saying back.
    return _sentence(
        f"Added a reminder {_quote(payload.get('title'))}",
        _when(payload.get("start")),
    )


def _update(payload: dict) -> str:
    when = _when(payload.get("start"), payload.get("end"))
    where = payload.get("location")
    return _sentence(
        f"Updated {_quote(payload.get('title'))}",
        when,
        f"at {where}" if where else "",
    )


def describe(intent: str | None, payload: dict | None, result: dict | None = None) -> str | None:
    """One sentence describing a completed write, or None for unknown intents."""
    p = payload or {}
    r = result if isinstance(result, dict) else {}

    if intent == "create_calendar_event":
        return _calendar_event(p)
    if intent == "create_meeting":
        return _meeting(p, r)
    if intent == "create_reminder":
        return _reminder(p)
    if intent == "update_calendar_event":
        return _update(p)
    if intent == "cancel_calendar_event":
        return _sentence(f"Cancelled {_quote(p.get('title'))}")
    if intent == "send_email":
        to = _recipients(p.get("to"))
        return _sentence("Sent your email", f"to {to}" if to else "",
                         f"about {_quote(p.get('subject'))}" if p.get("subject") else "")
    if intent == "create_draft":
        to = _recipients(p.get("to"))
        return _sentence("Saved a draft", f"to {to}" if to else "",
                         f"about {_quote(p.get('subject'))}" if p.get("subject") else "")
    if intent == "create_task":
        return _sentence(f"Added the task {_quote(p.get('title'))}")
    if intent == "create_contact":
        name = p.get("given_name") or "the contact"
        email = p.get("email")
        return _sentence(f"Saved {name}", f"({email})" if email else "", "to your contacts")
    return None
