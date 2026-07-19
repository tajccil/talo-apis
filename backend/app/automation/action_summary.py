"""Warm, natural "here's what I just did" sentences for completed write actions.

The chat never shows a raw payload back to the user, so every write intent gets a
sentence built from the compiled payload (and, where it adds something the user
cannot otherwise see, the API result — e.g. the Meet link). Owning this in the
backend keeps every client — this repo's React page, the MCP server, any other
frontend — saying the same thing.

The voice is friendly British English — a helpful assistant, never an API. So we
say "Brilliant! I've added …" and "All sorted! I've updated …" rather than
"Event created." / "Event updated successfully."

``describe`` returns ``None`` for an intent it does not know, letting the caller
fall back to its own wording rather than print something wrong.
"""
from __future__ import annotations

from datetime import datetime

# Ordinal weekday names for a friendly recurrence phrase.
_WEEKDAY_LABEL = {
    "monday": "Monday", "tuesday": "Tuesday", "wednesday": "Wednesday",
    "thursday": "Thursday", "friday": "Friday", "saturday": "Saturday",
    "sunday": "Sunday",
}
_FREQ_UNIT = {"daily": "day", "weekly": "week", "monthly": "month", "yearly": "year"}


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


def _ordinal(n: int) -> str:
    """1 -> '1st', 2 -> '2nd', 15 -> '15th'."""
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _recurrence_phrase(recurrence: dict | None) -> str:
    """A friendly "repeating every Thursday" clause, or "" for a one-off event.

    Reads the provider-agnostic recurrence dict (see
    ``intent_schemas._compile_recurrence``) so the confirmation says how often the
    event repeats — "You'll now go to the gym every Tuesday."
    """
    if not isinstance(recurrence, dict):
        return ""
    freq = recurrence.get("freq")
    # A day-only change ("make it Tuesday") carries no frequency in the payload —
    # the connector fills it from the existing rule. Read it as weekly so the
    # confirmation still says "now on Tuesdays" rather than going silent.
    if not freq and recurrence.get("days_of_week"):
        freq = "weekly"
    unit = _FREQ_UNIT.get(freq)
    if not unit:
        return ""
    interval = int(recurrence.get("interval") or 1)
    days = [
        _WEEKDAY_LABEL[d] for d in (recurrence.get("days_of_week") or [])
        if d in _WEEKDAY_LABEL
    ]

    if freq == "weekly" and days:
        day_text = _join(days)
        if interval == 1:
            core = f"repeating every {day_text}"
        elif interval == 2:
            core = f"repeating every other {day_text}"
        else:
            core = f"repeating every {interval} weeks on {day_text}"
    elif freq == "monthly" and recurrence.get("day_of_month"):
        nth = _ordinal(int(recurrence["day_of_month"]))
        every = "every month" if interval == 1 else f"every {interval} months"
        core = f"repeating on the {nth} of {every}"
    else:
        if interval == 1:
            core = "repeating every day" if freq == "daily" else f"repeating every {unit}"
        elif interval == 2 and freq == "weekly":
            core = "repeating every fortnight"
        else:
            core = f"repeating every {interval} {unit}s"

    end = recurrence.get("end") or {}
    if end.get("type") == "after" and end.get("count"):
        core += f" ({end['count']} times)"
    elif end.get("type") == "on_date" and end.get("date"):
        core += f" until {end['date']}"
    return core


def _calendar_event(payload: dict) -> str:
    when = _when(payload.get("start"), payload.get("end"))
    guests = _join(payload.get("attendees") or [])
    repeat = _recurrence_phrase(payload.get("recurrence"))
    return _sentence(
        f"Brilliant! I've added {_quote(payload.get('title'))} to your calendar",
        when,
        repeat,
        # "sent an invite to" (not just "with") -- a real invite email now
        # goes out to each guest (see calendar_connector.py's sendUpdates),
        # so the confirmation should say so plainly.
        f"and sent an invite to {guests}" if guests else "",
    )


def _meeting(payload: dict, result: dict) -> str:
    when = _when(payload.get("start"), payload.get("end"))
    guests = _join(result.get("attendees") or payload.get("attendees") or [])
    repeat = _recurrence_phrase(payload.get("recurrence"))
    text = _sentence(
        f"Brilliant! I've set up your Google Meet {_quote(payload.get('title'))}",
        when,
        repeat,
        f"and sent an invite to {guests}" if guests else "",
    )
    link = result.get("meeting_url")
    return f"{text} Everyone invited has the link: {link}" if link else text


def _reminder(payload: dict) -> str:
    # The end is the event's 15-minute tail, not something the user asked for —
    # a reminder is a moment, so only the start is worth saying back.
    return _sentence(
        f"Done! I'll remind you about {_quote(payload.get('title'))}",
        _when(payload.get("start")),
        _recurrence_phrase(payload.get("recurrence")),
    )


def _update(payload: dict, result: dict | None = None) -> str:
    when = _when(payload.get("start"), payload.get("end"))
    where = payload.get("location")
    # Prefer the final merged rule the connector actually applied (it knows the
    # existing frequency/interval); fall back to the payload's partial change.
    recurrence = (result or {}).get("recurrence") or payload.get("recurrence")
    repeat = _recurrence_phrase(recurrence)
    # A recurrence-only change ("make it Tuesday") reads best as "now repeats …";
    # a time/place change reads as "moved to …".
    if repeat and not when and not where:
        now_repeat = repeat.replace("repeating ", "", 1)
        return _sentence(f"All sorted! {_quote(payload.get('title'))} now repeats {now_repeat}")
    return _sentence(
        f"All sorted! I've updated {_quote(payload.get('title'))}",
        f"— now {when}" if when else "",
        repeat,
        f"at {where}" if where else "",
    )


def _iso(value):
    """Normalize a start/end that may be an ISO string OR a Google-shaped
    ``{"dateTime": ...}`` / ``{"date": ...}`` dict (Meet's execute result carries
    the latter) down to a plain ISO string."""
    if isinstance(value, dict):
        return value.get("dateTime") or value.get("date")
    return value


def _date_label(value) -> str:
    iso = _iso(value)
    dt = _parse(iso)
    return _day(dt) if dt else (str(iso) if iso else "")


def _time_label(value) -> str:
    dt = _parse(_iso(value))
    return _clock(dt) if dt else ""


def _event_success(kind: str, payload: dict, result: dict) -> dict:
    """The structured card fields for a created/updated/deleted calendar event.

    Prefers the connector result (authoritative — carries the real id, links and
    the times the server stored) and falls back to the compiled payload."""
    start = result.get("start") or payload.get("start")
    end = result.get("end") or payload.get("end")
    guests = [str(g) for g in (result.get("attendees") or payload.get("attendees") or []) if g]
    return {
        "kind": kind,
        "title": result.get("title") or payload.get("title"),
        "date": _date_label(start),
        "start": _time_label(start),
        "end": _time_label(end),
        "guests": guests,
        "meet_link": result.get("hangout_link") or result.get("meeting_url") or payload.get("meet_link"),
        "calendar": result.get("calendar_id") or payload.get("calendar_id") or "primary",
        "event_id": result.get("event_id") or payload.get("event_id"),
        "html_link": result.get("html_link"),
    }


def success(intent: str | None, payload: dict | None, result: dict | None = None) -> dict | None:
    """A structured "here's exactly what happened" object for a completed write,
    so every client can render a titled success card (title/date/start/end/guests/
    meet link/calendar) instead of re-deriving it from a raw payload. Returns
    ``None`` for intents without a structured card."""
    p = payload or {}
    r = result if isinstance(result, dict) else {}
    if intent in ("create_calendar_event", "create_meeting", "create_reminder"):
        kind = {
            "create_calendar_event": "calendar_event_created",
            "create_meeting": "meeting_created",
            "create_reminder": "reminder_created",
        }[intent]
        return _event_success(kind, p, r)
    if intent == "update_calendar_event":
        return _event_success("calendar_event_updated", p, r)
    if intent == "cancel_calendar_event":
        return _event_success("calendar_event_deleted", p, r)
    if intent == "create_task":
        return {"kind": "task_created", "title": p.get("title"),
                "due": _date_label(p.get("due")) if p.get("due") else None,
                "status": r.get("status") or "needsAction"}
    if intent == "create_contact":
        return {"kind": "contact_created",
                "name": " ".join(x for x in (p.get("given_name"), p.get("family_name")) if x) or None,
                "email": p.get("email"), "phone": p.get("phone")}
    return None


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
        return _update(p, r)
    if intent == "cancel_calendar_event":
        return _sentence(f"All done — I've cancelled {_quote(p.get('title'))}")
    if intent == "send_email":
        to = _recipients(p.get("to"))
        return _sentence("Done! I've sent your email", f"to {to}" if to else "",
                         f"about {_quote(p.get('subject'))}" if p.get("subject") else "")
    if intent == "create_draft":
        to = _recipients(p.get("to"))
        return _sentence("I've saved a draft", f"to {to}" if to else "",
                         f"about {_quote(p.get('subject'))}" if p.get("subject") else "",
                         "for you")
    if intent == "create_task":
        return _sentence(f"Added {_quote(p.get('title'))} to your tasks")
    if intent == "create_contact":
        name = p.get("given_name") or "the contact"
        email = p.get("email")
        return _sentence(f"Lovely! I've saved {name}", f"({email})" if email else "",
                         "to your contacts")
    return None
