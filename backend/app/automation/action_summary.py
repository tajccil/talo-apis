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


# ---------------------------------------------------------------------------
# Structured event diff + detail block (shared by update/delete replies AND the
# "what changed?" / "show me the event" read answers). Always compares STRUCTURED
# event objects (never re-parses a formatted string), and renders times from the
# real offset-aware datetime so 6:45 PM never displays as 6:45 AM.
# ---------------------------------------------------------------------------

def _clock12(dt: datetime) -> str:
    """"6:45 PM" — like ``_clock`` but upper-case AM/PM for the detail/diff block."""
    hour = dt.hour % 12 or 12
    return f"{hour}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'}"


def _date_short(value) -> str:
    dt = _parse(_iso(value))
    return f"{dt.day} {dt.strftime('%B')}" if dt else ""


def _time12(value) -> str:
    dt = _parse(_iso(value))
    return _clock12(dt) if dt else ""


def _guest_emails(attendees) -> list[str]:
    """Lowercased attendee emails from any shape: a bare string, Google
    ``{"email"}``, or Graph ``{"emailAddress": {"address"}}``."""
    out: list[str] = []
    for a in attendees or []:
        if isinstance(a, str):
            email = a
        elif isinstance(a, dict):
            email = a.get("email") or (a.get("emailAddress") or {}).get("address")
        else:
            email = None
        if email:
            out.append(str(email).strip().lower())
    return out


def _guest_label(email: str, name: str | None = None) -> str:
    """"Rizwan <rizwan@x.com>" — a friendly name (given, or derived from the
    local-part) plus the address."""
    nm = (name or "").strip()
    if not nm:
        nm = email.split("@", 1)[0].replace(".", " ").replace("_", " ").strip().title()
    return f"{nm} <{email}>" if nm and nm.lower() != email else email


def _event_view(ev: dict | None) -> dict:
    """Normalize a connector event / compiled payload to a comparable view."""
    ev = ev or {}
    start = ev.get("start") if ev.get("start") is not None else ev.get("start_time")
    end = ev.get("end") if ev.get("end") is not None else ev.get("end_time")
    return {
        "title": ev.get("title") or ev.get("summary"),
        "start": start,
        "end": end,
        "date": _date_short(start),
        "start_t": _time12(start),
        "end_t": _time12(end),
        "location": ev.get("location"),
        "meet": ev.get("hangout_link") or ev.get("meeting_url") or ev.get("html_link"),
        "recurrence": ev.get("recurrence"),
        "guests": _guest_emails(ev.get("attendees")),
    }


def _time_range(view: dict) -> str:
    if view["start_t"] and view["end_t"]:
        return f"{view['start_t']}–{view['end_t']}"
    return view["start_t"] or view["end_t"] or ""


def format_event_details(ev: dict | None) -> str:
    """The Title/Date/Start/End/Guests/Location/Meet block for one event."""
    v = _event_view(ev)
    lines: list[str] = []
    if v["title"]:
        lines.append(f"Title: {v['title']}")
    if v["date"]:
        lines.append(f"Date: {v['date']}")
    if v["start_t"]:
        lines.append(f"Start: {v['start_t']}")
    if v["end_t"]:
        lines.append(f"End: {v['end_t']}")
    if v["location"]:
        lines.append(f"Location: {v['location']}")
    if v["guests"]:
        lines.append("Guests:\n" + "\n".join(f"• {_guest_label(g)}" for g in v["guests"]))
    if v["meet"]:
        lines.append(f"Meet link: {v['meet']}")
    return "\n".join(lines)


def describe_event_changes(before: dict | None, after: dict | None) -> list[str]:
    """Bullet lines for every field that actually changed between two events.
    Only changed fields are reported; empty list when nothing changed."""
    b, a = _event_view(before), _event_view(after)
    out: list[str] = []
    if a["title"] and b["title"] != a["title"]:
        out.append(f"Title: {b['title']} → {a['title']}")
    if (b["start"], b["end"]) != (a["start"], a["end"]) and (a["start_t"] or a["end_t"]):
        out.append(f"Time: {_time_range(b)} → {_time_range(a)}")
    b_guests, a_guests = set(b["guests"]), set(a["guests"])
    for e in sorted(a_guests - b_guests):
        out.append(f"Added attendee: {_guest_label(e)}")
    for e in sorted(b_guests - a_guests):
        out.append(f"Removed attendee: {_guest_label(e)}")
    if a["location"] and b["location"] != a["location"]:
        out.append(f"Location: {b['location'] or '(none)'} → {a['location']}")
    if a["meet"] and b["meet"] != a["meet"]:
        out.append(f"Meet link: {a['meet']}")
    if a["recurrence"] and b["recurrence"] != a["recurrence"]:
        out.append("Recurrence updated")
    return out


def _bullets(lines: list[str]) -> str:
    return "\n".join(f"• {ln}" for ln in lines)


def update_reply(before: dict | None, after: dict | None) -> str:
    """The full update confirmation: what changed + the current event."""
    changes = describe_event_changes(before, after)
    details = format_event_details(after or before)
    if changes:
        return ("Updated successfully.\n\nChanges made:\n" + _bullets(changes)
                + (f"\n\nCurrent event:\n{details}" if details else ""))
    return "Updated successfully." + (f"\n\nCurrent event:\n{details}" if details else "")


def delete_reply(before: dict | None) -> str:
    details = format_event_details(before)
    if not details:
        return "Event deleted successfully. This event has been removed from your calendar."
    return ("Event deleted successfully.\n\nDeleted event:\n" + details
            + "\n\nThis event has been removed from your calendar.")


def change_answer(before: dict | None, after: dict | None) -> str:
    """Answer a read-only "what did you change?" from the remembered snapshot."""
    changes = describe_event_changes(before, after)
    if not changes:
        return "No changes have been made to this event since it was created."
    return "Here are the changes I made to your event:\n" + _bullets(changes)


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


def confirm_preview(intent: str | None, payload: dict | None) -> str:
    """Human confirm chip copy before a write runs (HITL). Never past-tense "I've…".

    Clients that already build "Ready to…" from the payload still work; this keeps
    persistence / API QA bubbles from showing a bare machine kind.
    """
    p = payload or {}
    title = p.get("title") or p.get("summary")
    when = _when(p.get("start"), p.get("end"))
    guests = _join(p.get("attendees") or []) if isinstance(p.get("attendees"), list) else ""

    if intent in ("create_calendar_event", "create_meeting") or (
        intent and "create_calendar" in intent
    ):
        core = f"Ready to schedule {_quote(title)}" if title else "Ready to schedule this"
        if when:
            core += f" {when}"
        if guests:
            core += f" with {guests}"
        return core + ". Confirm to apply."
    if intent == "create_reminder":
        return _sentence(
            f"Ready to set a reminder for {_quote(title)}",
            when,
            "Confirm to apply",
        ).rstrip(".") + "."
    if intent and "update_calendar" in intent:
        core = f"Ready to update {_quote(title)}" if title else "Ready to update that event"
        if when:
            core += f" to {when}"
        return core + ". Confirm to apply."
    if intent and "cancel_calendar" in intent:
        return (
            f"Ready to cancel {_quote(title)}. Confirm to apply."
            if title else "Ready to cancel that event. Confirm to apply."
        )
    if intent and "create_task" in intent:
        return f"Ready to add {_quote(title)} to your tasks. Confirm to apply."
    if intent and "complete_task" in intent:
        ids = p.get("task_ids") if isinstance(p.get("task_ids"), list) else None
        n = p.get("count") or (len(ids) if ids else 0)
        if p.get("complete_all") or (ids and len(ids) > 1) or (isinstance(n, int) and n > 1):
            count = n if isinstance(n, int) and n > 0 else (len(ids) if ids else 0)
            if count:
                return (
                    f"Ready to mark all {count} incomplete "
                    f"{'task' if count == 1 else 'tasks'} done. Confirm to apply."
                )
            return "Ready to mark all incomplete tasks done. Confirm to apply."
        if title:
            return f"Ready to mark {_quote(title)} done. Confirm to apply."
        return "Ready to mark that task done. Confirm to apply."
    if intent and "create_contact" in intent:
        name = p.get("given_name") or "this contact"
        return f"Ready to save {name} to your contacts. Confirm to apply."
    if intent and "send" in (intent or ""):
        to = _recipients(p.get("to"))
        return _sentence(
            "Ready to send that email",
            f"to {to}" if to else "",
            "Confirm to apply",
        ).rstrip(".") + "."
    return "Ready to proceed. Confirm to apply."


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
    if intent and "complete_task" in intent:
        n = (r or {}).get("completed_count") or p.get("count")
        ids = p.get("task_ids") if isinstance(p.get("task_ids"), list) else None
        if p.get("complete_all") or (isinstance(n, int) and n > 1) or (ids and len(ids) > 1):
            count = n if isinstance(n, int) and n > 0 else (len(ids) if ids else 0)
            if count:
                return _sentence(
                    f"Marked {count} incomplete {'task' if count == 1 else 'tasks'} done"
                )
            return _sentence("Marked your incomplete tasks done")
        if p.get("title"):
            return _sentence(f"Marked {_quote(p.get('title'))} done")
        return _sentence("Marked that task done")
    if intent == "create_contact":
        name = p.get("given_name") or "the contact"
        email = p.get("email")
        return _sentence(f"Lovely! I've saved {name}", f"({email})" if email else "",
                         "to your contacts")
    return None
