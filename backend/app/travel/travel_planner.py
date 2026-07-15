"""The travel planner: turn "take me to X" / "when should I leave?" into a
friendly, calendar-aware recommendation.

It composes tools that already exist rather than talking to Google directly:

  live location  -> origin (so we never ask "where are you?")
  calendar        -> the deadline + destination for "my next appointment"
  Maps directions -> distance, duration, live traffic
  Weather         -> conditions at the destination, turned into travel advice

The output carries both a machine-readable breakdown AND a ready-to-speak
``summary`` + ``suggestions`` list, so any client (chat, daily brief, mobile)
shows plain English, never raw JSON — mirroring the weather connector's pattern.

Deliberately Flask-light: ``now`` and everything user-specific are passed in or
read through the connectors, so this is unit-testable without a request.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.integrations.core.permission_policy import IntegrationError

# Minutes of slack to add on top of pure travel time, by mode — you don't want
# to arrive at the exact second a meeting starts.
_MODE_BUFFER_MIN = {"DRIVE": 10, "TWO_WHEELER": 10, "TRANSIT": 10, "BICYCLE": 5, "WALK": 5}

# Places that warrant a bigger head start than a normal buffer.
_BIG_BUFFER_HINTS = {
    "airport": 120, "terminal": 120,
    "station": 20, "railway": 20, "train": 20,
}

# Weather that should nudge an earlier departure.
_WET_WORDS = ("rain", "shower", "storm", "thunder", "snow", "sleet", "drizzle", "hail")


def _parse_dt(value) -> datetime | None:
    """Parse an ISO 8601 string (or bare ``YYYY-MM-DD``) to an aware UTC datetime."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        # Bare date → treat as midnight; all-day events give no useful "leave by".
        try:
            dt = datetime.strptime(text[:10], "%Y-%m-%d")
        except ValueError:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _duration_seconds(raw) -> int | None:
    """Routes API duration ('1234s') → int seconds."""
    if raw is None:
        return None
    try:
        return int(str(raw).rstrip("s").strip())
    except (TypeError, ValueError):
        return None


def _fmt_minutes(seconds: int | None) -> str | None:
    if seconds is None:
        return None
    mins = max(1, round(seconds / 60))
    if mins < 60:
        return f"{mins} minute{'s' if mins != 1 else ''}"
    hrs, rem = divmod(mins, 60)
    if rem:
        return f"{hrs} hour{'s' if hrs != 1 else ''} {rem} min"
    return f"{hrs} hour{'s' if hrs != 1 else ''}"


def _fmt_clock(dt: datetime, tzinfo) -> str:
    """'2:10 PM' in the user's timezone."""
    local = dt.astimezone(tzinfo) if tzinfo else dt
    return local.strftime("%-I:%M %p") if hasattr(local, "strftime") else str(local)


def _big_buffer_for(destination: str) -> int | None:
    d = (destination or "").lower()
    for hint, minutes in _BIG_BUFFER_HINTS.items():
        if hint in d:
            return minutes
    return None


class _Ctx:
    """Small holder so the connectors are built once per plan."""
    def __init__(self, user):
        from app.integrations.google.maps_connector import MapsConnector
        from app.integrations.google.weather_connector import WeatherConnector
        self.maps = MapsConnector(user)
        self.weather = WeatherConnector(user)


def _next_event_with_location(user, now: datetime) -> dict | None:
    """The soonest upcoming event (today/tomorrow) that has a venue, so
    "when should I leave?" can anchor to it without the user naming a place."""
    from app.calendar import calendar_aggregator

    start = now
    end = now + timedelta(hours=36)
    try:
        events = calendar_aggregator.get_unified_events(
            user, start=start.isoformat(), end=end.isoformat()
        )
    except Exception:  # noqa: BLE001 - no calendar / provider error → just skip
        return None
    for ev in events:
        loc = (ev.get("location") or "").strip()
        starts = _parse_dt(ev.get("start_time"))
        if loc and starts and starts >= now:
            return {"title": ev.get("title"), "location": loc,
                    "start": starts, "provider": ev.get("provider")}
    return None


def plan_travel(user, params: dict, *, now: datetime | None = None, tzinfo=None) -> dict:
    """Plan a trip. Returns a dict with ``summary``, ``suggestions`` and a
    structured breakdown. Raises ``IntegrationError`` only for a genuinely
    unusable request (no destination anywhere, no origin available)."""
    now = now or datetime.now(timezone.utc)
    ctx = _Ctx(user)

    # --- resolve origin: explicit → live location → give up ---
    from app.services import location_service
    origin = (params.get("origin") or "").strip() or None
    origin_is_here = origin is None
    if origin is None:
        origin = location_service.coords_str_for(user)
    if not origin:
        raise IntegrationError(
            "I don't know where you're starting from. Share your location and I'll plan the trip.",
        )

    # --- resolve destination + deadline: explicit, else the next event ---
    destination = (params.get("destination") or "").strip() or None
    arrive_by = _parse_dt(params.get("arrive_by"))
    anchor_event = None
    if not destination:
        anchor_event = _next_event_with_location(user, now)
        if anchor_event:
            destination = anchor_event["location"]
            arrive_by = arrive_by or anchor_event["start"]
    if not destination:
        raise IntegrationError(
            "Where would you like to go? Tell me a destination, "
            "or add a location to your next calendar event and I'll plan around it.",
        )

    travel_mode = (params.get("travel_mode") or "DRIVE").upper()

    # --- route with live traffic (the one call we can't do without) ---
    route = ctx.maps.execute_read_action("get_directions", {
        "origin": origin,
        "destination": destination,
        "travel_mode": travel_mode,
        "traffic_aware": True,
    })
    dur_s = _duration_seconds(route.get("duration"))
    static_s = _duration_seconds(route.get("duration_no_traffic"))

    # --- weather at the destination (advisory; never fail the plan on it) ---
    weather = None
    try:
        weather = ctx.weather.execute_read_action("current", {"location": destination})
    except Exception:  # noqa: BLE001 - weather is a nice-to-have
        weather = None

    # --- reason about it ---
    buffer_min = _big_buffer_for(destination) or _MODE_BUFFER_MIN.get(travel_mode, 10)
    leave_by = None
    if arrive_by and dur_s is not None:
        leave_by = arrive_by - timedelta(seconds=dur_s) - timedelta(minutes=buffer_min)

    heavy_traffic = bool(
        route.get("traffic_aware") and dur_s and static_s and dur_s > static_s * 1.2
    )
    wet = _weather_is_wet(weather)

    result = {
        "origin": "your current location" if origin_is_here else origin,
        "origin_raw": origin,
        "destination": destination,
        "travel_mode": travel_mode,
        "distance_km": route.get("distance_km"),
        "duration_text": route.get("duration_text"),
        "duration_seconds": dur_s,
        "traffic_aware": route.get("traffic_aware"),
        "heavy_traffic": heavy_traffic,
        "arrive_by": arrive_by.isoformat() if arrive_by else None,
        "leave_by": leave_by.isoformat() if leave_by else None,
        "buffer_minutes": buffer_min,
        "weather": weather,
        "static_map_path": route.get("static_map_path"),
        "event": (
            {"title": anchor_event["title"], "start": anchor_event["start"].isoformat()}
            if anchor_event else None
        ),
    }
    result["suggestions"] = _suggestions(result, wet)
    result["summary"] = _narrate(result, now, tzinfo, wet, anchor_event, leave_by)
    return result


def _weather_is_wet(weather: dict | None) -> bool:
    if not weather:
        return False
    cond = (weather.get("condition") or "").lower()
    if any(w in cond for w in _WET_WORDS):
        return True
    chance = weather.get("precipitation_chance_percent")
    return isinstance(chance, (int, float)) and chance >= 40


def _suggestions(r: dict, wet: bool) -> list[str]:
    out: list[str] = []
    if wet:
        out.append("Rain is likely along the way — leaving a little earlier is a good idea.")
    if r["heavy_traffic"]:
        out.append("Traffic is heavier than usual on this route right now.")
    big = _big_buffer_for(r["destination"])
    if big and big >= 120:
        out.append("It's an airport — allow extra time for check-in and security.")
    elif big:
        out.append("It's a station — arrive a few minutes early to find your platform.")
    dur = r["duration_seconds"]
    if dur and dur >= 2.5 * 3600 and r["travel_mode"] in ("DRIVE", "TWO_WHEELER"):
        out.append("It's a long drive — plan a fuel or rest stop along the way.")
    return out


def _narrate(r, now, tzinfo, wet, anchor_event, leave_by) -> str:
    """Compose the assistant-style paragraph the examples in the spec ask for."""
    dest = r["destination"]
    dur = r["duration_text"] or _fmt_minutes(r["duration_seconds"]) or "some time"

    # Opening line: anchor to the event if we have one.
    if anchor_event:
        ev_time = _fmt_clock(anchor_event["start"], tzinfo)
        title = anchor_event["title"] or "your next event"
        lead = f"You have {title} at {ev_time}"
        if dest:
            lead += f" at {dest}"
        lead += "."
    else:
        where = "your destination" if not dest else dest
        lead = f"Here's your trip to {where}."

    # Conditions sentence.
    conditions = []
    if r["heavy_traffic"]:
        conditions.append("traffic is heavier than usual")
    if wet:
        conditions.append("light rain is expected along your route")
    cond_sentence = ""
    if conditions:
        joined = " and ".join(conditions)
        cond_sentence = f" Right now {joined}."

    # Travel-time sentence.
    travel_sentence = f" The drive is about {dur} with current traffic." if r["travel_mode"] in ("DRIVE", "TWO_WHEELER") \
        else f" It's about {dur} away."

    # Recommendation.
    rec = ""
    if leave_by is not None:
        rec = f" I'd recommend leaving by {_fmt_clock(leave_by, tzinfo)} to arrive comfortably."
    elif r["weather"] and r["weather"].get("summary") and not conditions:
        rec = ""

    return (lead + cond_sentence + travel_sentence + rec).strip()
