"""Calendar section of the full Daily Brief.

Enriches the unified event feed (US-E1-API-5) into the shape the home screen
renders — adding all-day / duration / recurring / cancelled flags — WITHOUT
inventing data a provider didn't return. Fields the aggregator doesn't carry
(attendees, meeting links, priority) are surfaced only when present and
otherwise left empty, never fabricated.

Pure and I/O-free: the orchestrator fetches events once (filtered to the target
day and sorted) and passes them in, so this module just reshapes.
"""
from __future__ import annotations

from app.travel import travel_planner  # _parse_dt: tolerant ISO / bare-date parser

# Provider status strings that mean "this event isn't really happening".
_CANCELLED = {"cancelled", "canceled", "declined"}


def _is_all_day(start_time) -> bool:
    """All-day events carry a bare ``YYYY-MM-DD`` date, timed events an ISO
    timestamp with a ``T`` (or space) separator."""
    if not isinstance(start_time, str):
        return False
    value = start_time.strip()
    return bool(value) and "T" not in value and " " not in value and len(value) <= 10


def _duration_minutes(start, end) -> int | None:
    """Whole minutes between start and end for timed events; ``None`` for all-day
    or unparseable pairs (never a negative or zero-length duration)."""
    # All-day events carry bare dates; a day-count "duration" isn't meaningful.
    if _is_all_day(start) or _is_all_day(end):
        return None
    s = travel_planner._parse_dt(start)
    e = travel_planner._parse_dt(end)
    if not s or not e:
        return None
    minutes = int((e - s).total_seconds() // 60)
    return minutes if minutes > 0 else None


def _attendees(ev: dict) -> list:
    raw = ev.get("attendees")
    return list(raw) if isinstance(raw, list) else []


def enrich_event(ev: dict) -> dict:
    """One aggregator event -> the brief's richer, self-describing event shape."""
    start = ev.get("start_time")
    status = (ev.get("status") or "").strip().lower()
    return {
        "id": ev.get("id"),
        "title": ev.get("title"),
        "start_time": start,
        "end_time": ev.get("end_time"),
        "all_day": _is_all_day(start),
        "duration_minutes": _duration_minutes(start, ev.get("end_time")),
        "location": ev.get("location"),
        # Different providers name the video link differently; take the first present.
        "meeting_link": (
            ev.get("meeting_link")
            or ev.get("hangout_link")
            or ev.get("online_meeting_url")
            or ev.get("conference_url")
        ),
        "attendees": _attendees(ev),
        "priority": ev.get("priority"),
        "status": status or "confirmed",
        "cancelled": status in _CANCELLED,
        "recurring": bool(
            ev.get("recurring") or ev.get("is_recurring") or ev.get("recurring_event_id")
        ),
        "provider": ev.get("provider"),
    }


def build(events: list[dict]) -> list[dict]:
    """The enriched, chronologically-sorted calendar list for the target day.

    ``events`` are already day-filtered and start-sorted by the orchestrator;
    cancelled events are kept (flagged ``cancelled``) so the client can show
    "meeting X was cancelled" rather than silently dropping it.
    """
    return [enrich_event(e) for e in (events or [])]


def counts(calendar: list[dict]) -> dict:
    """Headline counts the greeting/summary reason over (never raises)."""
    active = [e for e in calendar if not e.get("cancelled")]
    return {
        "total": len(calendar),
        "active": len(active),
        "all_day": sum(1 for e in active if e.get("all_day")),
        "cancelled": sum(1 for e in calendar if e.get("cancelled")),
        "recurring": sum(1 for e in active if e.get("recurring")),
        "with_location": sum(1 for e in active if (e.get("location") or "").strip()),
    }
