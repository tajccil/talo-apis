"""Daily Brief service (US-E3-API-1) — events-only MVP.

The Daily Brief is the home-screen payoff for connecting a calendar. This first
slice returns **today's events only**; ``weather``/``travel``/``greeting`` are
present as ``null`` placeholders so the native home screen can build against the
final envelope now, and US-E3-API-2/-3 fill them in as purely additive fields.

Kept free of Flask/HTTP concerns (timezone is passed in, not read from
``current_app``) so it is unit-testable without a request context. It is a thin
wrapper over the calendar aggregator (US-E1-API-5) and reuses that event shape
verbatim — there is deliberately no second event schema.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore

from app.calendar import calendar_aggregator


def _tz(tz_name: str | None):
    if tz_name and ZoneInfo is not None:
        try:
            return ZoneInfo(tz_name)
        except Exception:
            pass
    return timezone.utc


def parse_brief_date(raw: str | None, tz) -> date:
    """Target date for the brief: a ``YYYY-MM-DD`` query param, else *today* in
    the user's timezone. Raises ``ValueError`` on a malformed param so the API
    can answer 400 rather than silently defaulting."""
    if raw is None or raw == "":
        return datetime.now(tz).date()
    return date.fromisoformat(raw)  # ValueError on anything but YYYY-MM-DD


def _local_date(start_time, tz) -> date | None:
    """The calendar-day an event falls on, in the target timezone.

    Handles both timed events (``2026-07-11T09:00:00Z`` / with an offset) and
    all-day events (a bare ``2026-07-11`` date, which is not timezone-shifted).
    Unparseable values return ``None`` so the event is excluded rather than
    crashing the brief.
    """
    if not isinstance(start_time, str) or not start_time.strip():
        return None
    value = start_time.strip()
    try:
        if "T" in value or " " in value:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(tz).date()
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def get_daily_brief(user, date=None, tz_name: str | None = None) -> dict:
    """Return the Daily Brief envelope for ``user`` on ``date`` (default: today).

    ``date`` is an optional ``YYYY-MM-DD`` string. ``tz_name`` is the user's
    timezone (an IANA name); until profiles land (US-E2-API-2) the caller passes
    the server ``DEFAULT_TIMEZONE``, falling back to UTC.
    """
    tz = _tz(tz_name)
    target = parse_brief_date(date, tz)

    # Scope the aggregator fetch to the target day, then filter defensively by
    # local date -- the aggregator's window is provider-dependent, but the brief
    # contract is strictly "this one day".
    start_iso = datetime.combine(target, datetime.min.time(), tz).isoformat()
    end_iso = datetime.combine(target + timedelta(days=1), datetime.min.time(), tz).isoformat()

    events = calendar_aggregator.get_unified_events(user, start_iso, end_iso)
    todays = [e for e in events if _local_date(e.get("start_time"), tz) == target]
    # The aggregator already sorts, but sort here too so the brief's own contract
    # ("events sorted by start_time") holds regardless of the source.
    todays.sort(key=lambda e: e.get("start_time") or "")

    brief = {
        "date": target.isoformat(),
        "events": todays,
        "weather": None,
        "travel": None,
        "greeting": None,
        "suggestions": [],
    }
    # Fill weather/travel/greeting/suggestions for the live day. Every leg is
    # best-effort: a missing location or an upstream error just leaves that field
    # null — the brief must never fail because an enrichment did.
    _enrich(brief, user, todays, tz, target)
    return brief


def _greeting(local_now: datetime) -> str:
    hour = local_now.hour
    if hour < 12:
        return "Good morning."
    if hour < 17:
        return "Good afternoon."
    return "Good evening."


def _current_weather(user) -> dict | None:
    from app.integrations.google.weather_connector import WeatherConnector
    from app.services import location_service

    coords = location_service.coords_str_for(user)
    if not coords:
        return None
    try:
        return WeatherConnector(user).execute_read_action("current", {"location": coords})
    except Exception:  # noqa: BLE001 - weather is advisory
        return None


def _next_travel(user, events: list[dict], now_utc: datetime, tz) -> dict | None:
    """A leave-by plan for the next upcoming event today that has a location."""
    from app.travel import travel_planner

    target_ev = None
    for e in events:
        loc = (e.get("location") or "").strip()
        starts = travel_planner._parse_dt(e.get("start_time"))
        if loc and starts and starts >= now_utc:
            target_ev = e
            break
    if not target_ev:
        return None
    try:
        return travel_planner.plan_travel(
            user,
            {"destination": target_ev["location"], "arrive_by": target_ev["start_time"]},
            now=now_utc, tzinfo=tz,
        )
    except Exception:  # noqa: BLE001 - no origin / upstream error → no travel card
        return None


def _enrich(brief: dict, user, events: list[dict], tz, target: date) -> None:
    now_utc = datetime.now(timezone.utc)
    # Weather/travel/greeting only make sense for the day the user is living now;
    # a brief for a past or future date stays events-only.
    if target != now_utc.astimezone(tz).date():
        return

    from app.travel import travel_planner

    brief["greeting"] = _greeting(now_utc.astimezone(tz))
    suggestions: list[str] = []

    weather = _current_weather(user)
    if weather:
        brief["weather"] = weather
        if travel_planner._weather_is_wet(weather):
            suggestions.append("Rain is likely today — keep an umbrella handy and allow extra travel time.")

    travel = _next_travel(user, events, now_utc, tz)
    if travel:
        brief["travel"] = travel
        # The plan already phrases the leave-by advice; surface it as the lead
        # suggestion, then its own tactical notes (traffic/airport/rest stop).
        if travel.get("summary"):
            suggestions.append(travel["summary"])
        for s in travel.get("suggestions") or []:
            if s not in suggestions:
                suggestions.append(s)

    brief["suggestions"] = suggestions
