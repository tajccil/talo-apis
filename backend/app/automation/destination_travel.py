"""Destination-aware travel chat: Places resolve → confirm → optional calendar
location attach → E3 ``plan_travel``.

Chat owns collecting and confirming the destination; Daily Brief only consumes
the saved calendar event location (no destination inference there).
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from app.automation import location as location_mod
from app.automation import slot_filler
from app.integrations.core.permission_policy import IntegrationError

# Cue phrases that introduce a destination. Order: longer / more specific first.
_DEST_CUE_RE = re.compile(
    r"(?:"
    r"i(?:'|\u2019)?m\s+going\s+to|"
    r"i\s+am\s+going\s+to|"
    r"im\s+going\s+to|"
    r"on\s+my\s+way\s+to|"
    r"heading\s+to|headed\s+to|"
    r"travell?ing\s+to|"
    r"take\s+me\s+to|"
    r"navigate\s+to|navigate|"
    r"drive\s+to|get\s+to|go\s+to|"
    r"leave\s+for|directions\s+to|how\s+long\s+to|way\s+to|"
    r"plan\s+travel\s+to|plan\s+(?:a\s+)?trip\s+to"
    r")\s+(.+)",
    re.I,
)

_DECLINE_RE = re.compile(
    r"^\s*(?:no|nope|nah|no\s+thanks|don'?t|do\s+not|skip|not\s+now|"
    r"without\s+(?:the\s+)?(?:event|calendar)|just\s+(?:the\s+)?travel|"
    r"travel\s+only)\s*[.!,]*\s*$",
    re.I,
)

_INDEX_RE = re.compile(r"^\s*(\d{1,2})(?:\s*[.)])?\s*$")

STAGE_PLACE_CONFIRM = "place_confirm"
STAGE_PLACE_SELECTION = "place_selection"
STAGE_EVENT_CONFIRM = "event_location_confirm"
STAGE_EVENT_SELECTION = "event_location_selection"

PENDING_KEY = "pending_destination"


def extract_destination_phrase(text: str) -> str | None:
    """Pull the place fragment after a travel cue, cleaned of trailing fluff."""
    m = _DEST_CUE_RE.search(text or "")
    if not m:
        return None
    return location_mod.clean_place_text(m.group(1))


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def classify_matches(query: str, places: list[dict]) -> str:
    """Return ``high``, ``ambiguous``, or ``none``.

    Never silently pick among multiple Places results unless exactly one name
    equals / starts-with the query (normalized) and the others do not.
    """
    if not places:
        return "none"
    if len(places) == 1:
        return "high"
    q = _norm(query)
    if not q:
        return "ambiguous"
    exact = []
    for p in places:
        name = _norm(p.get("name") or "")
        if name == q or name.startswith(q + " ") or q.startswith(name):
            exact.append(p)
    if len(exact) == 1:
        return "high"
    return "ambiguous"


def search_places(user, query: str, *, max_results: int = 5) -> list[dict]:
    """Text-search Places; bias toward the user's live location when known."""
    from app.integrations.google.maps_connector import MapsConnector
    from app.services import location_service

    params: dict = {"query": query, "max_results": max_results}
    coords = location_service.coords_str_for(user)
    if coords:
        params["location"] = coords
    result = MapsConnector(user).execute_read_action("search_places", params)
    places = []
    for p in (result or {}).get("places") or []:
        places.append({
            "place_id": p.get("place_id") or p.get("id"),
            "name": p.get("name") or (p.get("displayName") or {}).get("text"),
            "address": p.get("address") or p.get("formattedAddress"),
            "location": p.get("location"),
            "rating": p.get("rating"),
        })
    return [p for p in places if p.get("name")]


def normalized_location(place: dict) -> str:
    """Calendar ``location`` string: display name, optionally with address."""
    name = (place.get("name") or "").strip()
    address = (place.get("address") or "").strip()
    if name and address and _norm(address) != _norm(name) and name.lower() not in address.lower():
        return f"{name}, {address}"
    return name or address


def slim_place(place: dict) -> dict:
    return {
        "place_id": place.get("place_id"),
        "name": place.get("name"),
        "address": place.get("address"),
    }


def build_place_confirm(place: dict, query: str) -> dict:
    label = place.get("name") or query
    prompt = f"Did you mean {label}?"
    return {
        "reply": STAGE_PLACE_CONFIRM,
        "message": prompt,
        "ask": prompt,
        "suggestions": ["Yes", "No", "Show other places"],
        "places": [slim_place(place)],
        "pending": {
            "stage": STAGE_PLACE_CONFIRM,
            "query": query,
            "candidates": [slim_place(place)],
        },
    }


def build_place_selection(places: list[dict], query: str) -> dict:
    lines = ["Did you mean:"]
    suggestions = []
    slim = [slim_place(p) for p in places[:5]]
    for i, p in enumerate(slim, 1):
        label = p.get("name") or f"Option {i}"
        addr = p.get("address")
        lines.append(f"{i}. {label}" + (f" — {addr}" if addr else ""))
        suggestions.append(label)
    prompt = "\n".join(lines)
    return {
        "reply": STAGE_PLACE_SELECTION,
        "message": prompt,
        "ask": prompt,
        "suggestions": suggestions,
        "places": slim,
        "pending": {
            "stage": STAGE_PLACE_SELECTION,
            "query": query,
            "candidates": slim,
        },
    }


def build_no_places(query: str) -> dict:
    prompt = (
        f"I couldn't find a place matching \"{query}\". "
        "Try a fuller name or address?"
    )
    return {
        "reply": "place_not_found",
        "message": prompt,
        "ask": prompt,
        "suggestions": [f"Search for {query}", "Plan travel without a place name"],
        "pending": None,
    }


def list_attachable_events(user, *, now: datetime | None = None) -> list[dict]:
    """Upcoming events (next 36h) that have no location yet."""
    from app.calendar import calendar_aggregator
    from app.travel.travel_planner import _parse_dt

    now = now or datetime.now(timezone.utc)
    try:
        events = calendar_aggregator.get_unified_events(
            user, start=now.isoformat(), end=(now + timedelta(hours=36)).isoformat(),
        )
    except Exception:  # noqa: BLE001
        return []
    out = []
    for ev in events or []:
        loc = (ev.get("location") or "").strip()
        starts = _parse_dt(ev.get("start_time") or ev.get("start"))
        if loc or not starts or starts < now:
            continue
        out.append({
            "id": ev.get("id") or ev.get("event_id"),
            "event_id": ev.get("id") or ev.get("event_id"),
            "calendar_id": ev.get("calendar_id") or "primary",
            "title": ev.get("title") or ev.get("summary") or "(untitled)",
            "start_time": starts.isoformat(),
            "provider": ev.get("provider") or "google",
        })
    return out


def _fmt_event_clock(iso: str, tzinfo=None) -> str:
    from app.travel.travel_planner import _fmt_clock, _parse_dt
    dt = _parse_dt(iso)
    if not dt:
        return ""
    return _fmt_clock(dt, tzinfo or timezone.utc)


def build_event_location_confirm(event: dict, place: dict, *, tzinfo=None) -> dict:
    loc = normalized_location(place)
    when = _fmt_event_clock(event.get("start_time") or "", tzinfo)
    title = event.get("title") or "your event"
    when_bit = f" at {when}" if when else ""
    prompt = (
        f"I found your upcoming event '{title}'{when_bit}. "
        f"Should I use '{loc}' as its location?"
    )
    return {
        "reply": STAGE_EVENT_CONFIRM,
        "message": prompt,
        "ask": prompt,
        "suggestions": ["Yes", "No — just plan travel"],
        "pending": {
            "stage": STAGE_EVENT_CONFIRM,
            "chosen_place": slim_place(place),
            "candidate_events": [event],
            "query": place.get("name"),
            "candidates": [slim_place(place)],
        },
    }


def build_event_location_selection(events: list[dict], place: dict, *, tzinfo=None) -> dict:
    from app.automation.event_resolution import build_event_selection, event_card

    loc = normalized_location(place)
    # Reuse the card shape; verb falls back to "update".
    selection = build_event_selection("set_location", events)
    selection["message"] = (
        f"Which upcoming event should get '{loc}' as its location?"
    )
    lines = [selection["message"]]
    suggestions = []
    for i, ev in enumerate(events[:8], 1):
        when = _fmt_event_clock(ev.get("start_time") or "", tzinfo)
        label = ev.get("title") or "(untitled)"
        lines.append(f"{i}. {label}" + (f" ({when})" if when else ""))
        suggestions.append(label)
    suggestions.append("None — just plan travel")
    prompt = "\n".join(lines)
    return {
        "reply": "event_selection",
        "message": prompt,
        "ask": prompt,
        "suggestions": suggestions,
        "event_selection": selection,
        "pending": {
            "stage": STAGE_EVENT_SELECTION,
            "chosen_place": slim_place(place),
            "candidate_events": events[:8],
            "query": place.get("name"),
            "candidates": [slim_place(place)],
        },
    }


def pick_place_from_reply(message: str, pending: dict) -> dict | None:
    """Resolve yes / index / name against pending place candidates."""
    candidates = list(pending.get("candidates") or [])
    if not candidates:
        return None
    stage = pending.get("stage")
    text = (message or "").strip()

    if stage == STAGE_PLACE_CONFIRM:
        if slot_filler.is_affirmation(text):
            return candidates[0]
        if _DECLINE_RE.match(text) or re.search(r"show\s+other|other\s+places", text, re.I):
            return None  # caller re-searches / shows selection
        # Name match still allowed
    m = _INDEX_RE.match(text)
    if m:
        idx = int(m.group(1)) - 1
        if 0 <= idx < len(candidates):
            return candidates[idx]
    n = _norm(text)
    if n:
        for p in candidates:
            name = _norm(p.get("name") or "")
            if name == n or name.startswith(n) or n in name:
                return p
    return None


def pick_event_from_reply(message: str, pending: dict, event_id: str | None = None) -> dict | None:
    events = list(pending.get("candidate_events") or [])
    if event_id:
        for ev in events:
            if (ev.get("event_id") or ev.get("id")) == event_id:
                return ev
    if not events:
        return None
    text = (message or "").strip()
    if pending.get("stage") == STAGE_EVENT_CONFIRM and slot_filler.is_affirmation(text):
        return events[0]
    m = _INDEX_RE.match(text)
    if m:
        idx = int(m.group(1)) - 1
        if 0 <= idx < len(events):
            return events[idx]
    # "Selected: Title (time)" from the frontend event card
    sel = re.match(r"^selected:\s*(.+?)(?:\s*\(|$)", text, re.I)
    if sel:
        text = sel.group(1).strip()
    n = _norm(text)
    if n and n not in ("none", "none just plan travel", "just plan travel", "travel only"):
        for ev in events:
            title = _norm(ev.get("title") or "")
            if title == n or title.startswith(n) or n in title:
                return ev
    return None


def is_decline_attach(message: str) -> bool:
    text = (message or "").strip()
    if _DECLINE_RE.match(text):
        return True
    low = text.lower()
    return any(
        p in low for p in (
            "just plan", "travel only", "without the event", "don't update",
            "do not update", "skip the event", "none — just", "none - just",
            "none just plan",
        )
    )


def run_travel(user, destination: str, *, arrive_by=None, now=None, tzinfo=None) -> dict:
    """Thin wrapper — reuses Epic E3 ``plan_travel``; no duplicated routing."""
    from app.travel import travel_planner

    params: dict = {"destination": destination}
    if arrive_by:
        params["arrive_by"] = (
            arrive_by.isoformat() if isinstance(arrive_by, datetime) else arrive_by
        )
    return travel_planner.plan_travel(user, params, now=now, tzinfo=tzinfo)


def format_travel_reply(plan: dict) -> str:
    """Prose covering destination, distance, duration, traffic, leave/arrive, weather."""
    if not plan:
        return "I couldn't plan that trip right now."
    if plan.get("summary"):
        # Append a compact structured breakdown under the narrative summary.
        parts = [plan["summary"]]
        detail = []
        if plan.get("destination"):
            detail.append(f"Destination: {plan['destination']}")
        if plan.get("distance_km") is not None:
            detail.append(f"Distance: {plan['distance_km']} km")
        if plan.get("duration_text"):
            detail.append(f"Duration: {plan['duration_text']}")
        if plan.get("heavy_traffic"):
            detail.append("Traffic: heavier than usual")
        elif plan.get("traffic_aware"):
            detail.append("Traffic: live conditions factored in")
        if plan.get("leave_by"):
            detail.append(f"Leave by: {plan['leave_by']}")
        if plan.get("arrive_by"):
            detail.append(f"Arrive by: {plan['arrive_by']}")
        weather = plan.get("weather") or {}
        if weather.get("condition") or weather.get("summary"):
            detail.append(
                f"Weather: {weather.get('summary') or weather.get('condition')}"
            )
        if detail:
            parts.append("\n".join(detail))
        return "\n\n".join(parts)
    return f"Here's your trip to {plan.get('destination') or 'your destination'}."


def travel_suggestions(plan: dict) -> list[str]:
    out: list[str] = []
    for s in (plan or {}).get("suggestions") or []:
        if s and s not in out:
            out.append(s)
    leave_by = (plan or {}).get("leave_by")
    if leave_by:
        try:
            from app.travel.travel_planner import _fmt_clock, _parse_dt
            dt = _parse_dt(leave_by)
            if dt:
                tip = f"Leave by {_fmt_clock(dt, None)} to arrive comfortably."
                if tip not in out:
                    out.insert(0, tip)
        except Exception:  # noqa: BLE001
            pass
    return out[:6]


def update_event_location(user, event: dict, location: str) -> dict:
    """Write the confirmed place onto the calendar event (soft-confirmed)."""
    from app.automation import execution_policy

    provider = (event.get("provider") or "google").lower()
    tool = (
        "outlook_calendar_update_event"
        if provider in ("microsoft", "outlook")
        else "calendar_update_event"
    )
    payload = {
        "event_id": event.get("event_id") or event.get("id"),
        "calendar_id": event.get("calendar_id") or "primary",
        "location": location,
    }
    return execution_policy.run(user, tool, payload, confirmed=True)


def begin_resolution(user, query: str) -> dict:
    """Search Places and return a confirm / selection / not-found payload."""
    places = search_places(user, query)
    kind = classify_matches(query, places)
    if kind == "none":
        return build_no_places(query)
    if kind == "high":
        # Prefer the unique exact match when classify narrowed it.
        q = _norm(query)
        chosen = places[0]
        if len(places) > 1:
            for p in places:
                name = _norm(p.get("name") or "")
                if name == q or name.startswith(q + " ") or q.startswith(name):
                    chosen = p
                    break
        return build_place_confirm(chosen, query)
    return build_place_selection(places, query)


def after_place_chosen(user, place: dict, *, now=None, tzinfo=None) -> dict:
    """Ask about attaching to a location-less event, or proceed to travel."""
    events = list_attachable_events(user, now=now)
    if len(events) == 1:
        return build_event_location_confirm(events[0], place, tzinfo=tzinfo)
    if len(events) > 1:
        return build_event_location_selection(events, place, tzinfo=tzinfo)
    return {"proceed_travel": True, "place": place, "event": None}


def finalize_travel(
    user, place: dict, event: dict | None = None, *, now=None, tzinfo=None,
) -> dict:
    """Optional calendar write, then ``plan_travel`` + formatted reply."""
    destination = normalized_location(place)
    arrive_by = None
    if event:
        try:
            update_event_location(user, event, destination)
        except Exception as exc:  # noqa: BLE001 — still try to plan travel
            if not isinstance(exc, IntegrationError):
                pass
        arrive_by = event.get("start_time")
    try:
        plan = run_travel(user, destination, arrive_by=arrive_by, now=now, tzinfo=tzinfo)
    except IntegrationError as exc:
        return {
            "reply": "travel_plan_error",
            "message": getattr(exc, "message", None) or str(exc),
            "suggestions": ["Share my location", f"Directions to {destination}"],
            "result": None,
        }
    return {
        "reply": "travel_plan",
        "message": format_travel_reply(plan),
        "suggestions": travel_suggestions(plan),
        "result": plan,
    }
