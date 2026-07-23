"""Destination-aware travel: Places resolve, calendar location attach, E3 plan.

Two entry points:

1. **Chat cues** ("I'm going to X") — confirm / disambiguate, then plan.
2. **Post-write enrichment** — after calendar create/update (including conflict
   time changes), detect a *confirmed* destination (location field, explicit
   place cue, or place-like title), persist it, plan travel, and warm the brief
   travel cache so ``GET /api/brief`` is non-null.

Person appointments ("with Sneh A") and other ambiguous titles never auto-
geocode; the assistant asks whether the entity is a person, clinic, or location
before travel runs.

Daily Brief still does not invent destinations; it reads event ``location``
(and the optional warm cache).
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
STAGE_TITLE_MEANING = "title_meaning"

PENDING_KEY = "pending_destination"

# Calendar writes that should trigger Epic E3 travel enrichment.
CALENDAR_TRAVEL_ENRICH_TOOLS = frozenset({
    "calendar_create_event", "outlook_calendar_create_event",
    "meet_create_meeting", "outlook_calendar_create_meeting",
    "calendar_update_event", "outlook_calendar_update_event",
})

# Titles that are almost never a Places destination (skip auto-enrich when
# there is no location field). Keep this narrow so "Meghana Hotel", "Airport",
# "Gym", "Office" still resolve.
_NON_PLACE_TITLE_RE = re.compile(
    r"^\s*(?:"
    r"daily\s+standup|standup|stand-?up|sync|1\s*[:/]\s*1|one[\s-]?on[\s-]?one|"
    r"catch[\s-]?up|retro(spective)?|sprint\s+planning|planning|"
    r"all[\s-]?hands|town\s*hall|interview|performance\s+review|"
    r"reminder|todo|to-?do|focus\s+time|deep\s+work|ooo|out\s+of\s+office|"
    r"birthday|anniversary|holiday|pto|vacation|leave|"
    r"meeting|event|appointment|call|zoom|teams"
    r")\s*$",
    re.I,
)

# "appointment/meeting with X" — X may be a person, clinic, or place.
_WITH_ENTITY_RE = re.compile(
    r"\b(?:appointment|appointments|meeting|meetings|call|calls|sync|"
    r"catch[\s-]?up|1\s*[:/]\s*1|one[\s-]?on[\s-]?one|interview)\b"
    r".*?\bwith\b\s+(.+)$",
    re.I,
)

# Venue / business nouns that mark a title as place-like (safe for Places).
_PLACE_HINT_RE = re.compile(
    r"\b(?:hotel|hotels|resort|resorts|hospital|hospitals|clinic|clinics|"
    r"airport|airports|restaurant|restaurants|cafe|cafes|café|mall|malls|"
    r"office|offices|gym|gyms|station|stations|temple|temples|college|"
    r"colleges|school|schools|spa|spas|salon|salons|studio|studios|"
    r"park|parks|stadium|theatre|theater|cinema|pharmacy|dentist|"
    r"dental|doctor|doctors|medical|centre|center|campus|branch|"
    r"showroom|warehouse|factory|museum|gallery|library|"
    r"church|mosque|gurudwara|ashram)\b",
    re.I,
)

# User rejects the assistant's interpretation of the appointment/place.
_INTERPRETATION_CORRECTION_RE = re.compile(
    r"(?:"
    r"^\s*no,?\s+not\s+this\b|"
    r"\bthat'?s\s+not\s+what\s+i\s+meant\b|"
    r"\byou\s+misunderstood\b|"
    r"\byou\s+(?:got|have)\s+(?:it|that)\s+wrong\b|"
    r"\bwrong\s+(?:one|place|person|interpretation)\b|"
    r"\bnot\s+what\s+i\s+(?:meant|wanted|asked)\b|"
    r"\bi\s+meant\b|"
    r"\bi\s+didn'?t\s+mean\b"
    r")",
    re.I,
)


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
    if event and plan:
        _persist_event_travel(user, event, destination, plan, place)
        _warm_brief_travel_cache(
            user, destination, arrive_by, plan, tzinfo=tzinfo,
        )
    return {
        "reply": "travel_plan",
        "message": format_travel_reply(plan),
        "suggestions": travel_suggestions(plan),
        "result": plan,
    }


def _pick_high_confidence_place(query: str, places: list[dict]) -> dict | None:
    if classify_matches(query, places) != "high":
        return None
    q = _norm(query)
    chosen = places[0]
    if len(places) > 1 and q:
        for p in places:
            name = _norm(p.get("name") or "")
            if name == q or name.startswith(q + " ") or q.startswith(name):
                return p
    return chosen


def _event_snapshot_from_write(tool: str, payload: dict, result: dict | None) -> dict:
    """Build a minimal event dict from a successful create/update write."""
    result = result or {}
    payload = payload or {}
    provider = "microsoft" if "outlook" in (tool or "") else "google"
    eid = (
        result.get("event_id") or result.get("id")
        or payload.get("event_id") or payload.get("id")
    )
    start = (
        result.get("start_time") or result.get("start")
        or payload.get("start") or payload.get("start_time")
    )
    title = result.get("title") or result.get("summary") or payload.get("title") or ""
    location = (result.get("location") or payload.get("location") or "").strip() or None
    return {
        "id": eid,
        "event_id": eid,
        "calendar_id": result.get("calendar_id") or payload.get("calendar_id") or "primary",
        "title": title,
        "start_time": start,
        "location": location,
        "provider": result.get("provider") or provider,
    }


_AT_TO_PLACE_RE = re.compile(
    r"(?:^|\b)(?:at|to|@|near)\s+(.+)$",
    re.I,
)


def is_interpretation_correction(message: str) -> bool:
    """True when the user rejects the current appointment/place interpretation."""
    return bool(_INTERPRETATION_CORRECTION_RE.search(message or ""))


def _with_entity(title: str) -> str | None:
    m = _WITH_ENTITY_RE.search(title or "")
    if not m:
        return None
    return location_mod.clean_place_text(m.group(1)) or None


def _looks_place_like(text: str) -> bool:
    return bool(_PLACE_HINT_RE.search(text or ""))


def classify_event_destination(event: dict) -> dict:
    """Decide whether post-write travel may use this event.

    Returns ``{"kind", "query", "label"}`` where ``kind`` is one of:
    - ``confirmed_location`` — location field already set
    - ``explicit_place`` — title has at/to/@/near or a travel cue
    - ``place_like`` — title looks like a venue/business (hotel, clinic, …)
    - ``person`` — appointment/meeting with a person (no place cues)
    - ``ambiguous`` — could be person, clinic, or location — ask first
    - ``none`` — non-place / skip travel
    """
    loc = (event.get("location") or "").strip()
    if loc:
        return {"kind": "confirmed_location", "query": loc, "label": loc}

    title = (event.get("title") or event.get("summary") or "").strip()
    if not title:
        return {"kind": "none", "query": None, "label": None}

    m = _AT_TO_PLACE_RE.search(title)
    if m:
        extracted = location_mod.clean_place_text(m.group(1))
        if extracted:
            return {"kind": "explicit_place", "query": extracted, "label": extracted}

    phrase = extract_destination_phrase(title)
    if phrase:
        return {"kind": "explicit_place", "query": phrase, "label": phrase}

    if _NON_PLACE_TITLE_RE.match(title):
        return {"kind": "none", "query": None, "label": None}

    entity = _with_entity(title)
    if entity:
        if _looks_place_like(entity) or _looks_place_like(title):
            return {"kind": "place_like", "query": entity, "label": entity}
        # "appointment with Sneh A" — person vs clinic vs location is unclear.
        return {"kind": "ambiguous", "query": None, "label": entity}

    if _looks_place_like(title):
        return {"kind": "place_like", "query": title, "label": title}

    # Bare title with no place cues — never auto-geocode (e.g. a person's name).
    return {"kind": "ambiguous", "query": None, "label": title}


def _destination_query_for_event(event: dict) -> str | None:
    """Return a Places query only for confirmed / explicit / place-like titles.

    Never returns a bare person-name or ambiguous appointment title.
    """
    decision = classify_event_destination(event)
    if decision["kind"] in ("confirmed_location", "explicit_place", "place_like"):
        return decision.get("query")
    return None


def build_title_meaning_clarification(event: dict, label: str) -> dict:
    """Ask whether an ambiguous title entity is a person, clinic, or location."""
    name = (label or "that").strip() or "that"
    prompt = (
        f"Is {name}:\n"
        f"1. a person?\n"
        f"2. a clinic or business?\n"
        f"3. a location?"
    )
    return {
        "reply": STAGE_TITLE_MEANING,
        "message": prompt,
        "ask": prompt,
        "status": "needs_title_clarification",
        "suggestions": [
            f"{name} is a person",
            f"{name} is a clinic or business",
            f"{name} is a location",
        ],
        "pending": {
            "stage": STAGE_TITLE_MEANING,
            "label": name,
            "after_write": True,
            "event": {
                "id": event.get("id") or event.get("event_id"),
                "event_id": event.get("event_id") or event.get("id"),
                "calendar_id": event.get("calendar_id") or "primary",
                "title": event.get("title") or "",
                "start_time": event.get("start_time") or event.get("start"),
                "location": event.get("location"),
                "provider": event.get("provider") or "google",
            },
            "arrive_by": event.get("start_time") or event.get("start"),
        },
    }


def interpret_title_meaning_reply(message: str) -> str | None:
    """Map a clarification reply to ``person`` / ``place`` / ``none``.

    ``place`` covers both clinic/business and location — both enable Places.
    """
    text = (message or "").strip()
    if not text:
        return None
    low = text.lower()
    m = _INDEX_RE.match(text)
    if m:
        idx = int(m.group(1))
        if idx == 1:
            return "person"
        if idx in (2, 3):
            return "place"
    if re.search(r"\bperson\b|\bsomeone\b|\bcontact\b|\bfriend\b|\bcolleague\b", low):
        return "person"
    if re.search(
        r"\bclinic\b|\bbusiness\b|\bhospital\b|\boffice\b|\bcompany\b|"
        r"\blocation\b|\bplace\b|\bvenue\b|\baddress\b",
        low,
    ):
        return "place"
    if re.search(r"\b(?:just\s+)?(?:a\s+)?(?:calendar\s+)?(?:event|appointment|meeting)\b", low) \
            and not re.search(r"\b(?:clinic|place|location|hospital)\b", low):
        return "person"
    return None


def continue_after_title_meaning(
    user,
    pending: dict,
    meaning: str,
    *,
    now: datetime | None = None,
    tzinfo=None,
    override_query: str | None = None,
) -> dict:
    """Resume post-write enrichment after the user clarifies title meaning."""
    event = dict(pending.get("event") or {})
    if meaning == "person":
        return {
            "reply": "title_meaning_person",
            "message": (
                "Got it — I'll treat that as an appointment with a person and "
                "won't plan travel."
            ),
            "suggestions": [],
            "pending": None,
            "status": "skipped_travel",
        }
    query = (override_query or pending.get("label") or event.get("title") or "").strip()
    if not query:
        return {
            "reply": "title_meaning_unclear",
            "message": "What location should I use for travel?",
            "suggestions": [],
            "pending": None,
        }
    try:
        places = search_places(user, query)
        place = _pick_high_confidence_place(query, places)
    except Exception:  # noqa: BLE001
        places = []
        place = None
    if place:
        return complete_after_write_place(
            user, place, pending, now=now, tzinfo=tzinfo,
        )
    if places:
        return build_after_write_place_selection(places, query, event)
    return {
        "reply": "place_not_found",
        "message": (
            f"I couldn't find a place matching \"{query}\". "
            "Share a fuller name or address if you'd like travel planning."
        ),
        "suggestions": [f"Search for {query}"],
        "pending": None,
    }


def _persist_event_travel(user, event: dict, destination: str, plan: dict, place: dict | None) -> None:
    """Save travel metadata keyed by calendar event id for brief reads."""
    if not plan or not event:
        return
    eid = event.get("event_id") or event.get("id")
    if not eid:
        return
    try:
        from app.models.event_travel import save_event_travel

        save_event_travel(
            user,
            event_id=str(eid),
            destination=destination,
            start_time=event.get("start_time") or event.get("start"),
            travel=plan,
            place=slim_place(place) if place else None,
        )
    except Exception:  # noqa: BLE001
        pass


def _warm_brief_travel_cache(user, destination: str, arrive_by, plan: dict, *, tzinfo=None) -> None:
    """Store travel under the same key ``brief_service._next_travel`` reads."""
    from app.models import CACHE_TRAVEL, brief_cache
    from app.travel.travel_planner import _parse_dt

    start = _parse_dt(arrive_by)
    if not start or not plan:
        return
    tz = tzinfo or timezone.utc
    date_key = start.astimezone(tz).date().isoformat()
    start_iso = arrive_by if isinstance(arrive_by, str) else start.isoformat()
    key = f"{date_key}:{destination}:{start_iso}"
    try:
        brief_cache.cache_set(str(user.id), CACHE_TRAVEL, key, plan, 900)
    except Exception:  # noqa: BLE001 — cache is best-effort
        pass


def build_after_write_place_selection(places: list[dict], query: str, event: dict) -> dict:
    """Ambiguous Places after a calendar write — ask the user to choose."""
    base = build_place_selection(places, query)
    pending = dict(base.get("pending") or {})
    pending["after_write"] = True
    pending["event"] = {
        "id": event.get("id") or event.get("event_id"),
        "event_id": event.get("event_id") or event.get("id"),
        "calendar_id": event.get("calendar_id") or "primary",
        "title": event.get("title") or "",
        "start_time": event.get("start_time") or event.get("start"),
        "location": event.get("location"),
        "provider": event.get("provider") or "google",
    }
    pending["arrive_by"] = event.get("start_time") or event.get("start")
    base["pending"] = pending
    base["status"] = "needs_place_selection"
    return base


def complete_after_write_place(
    user,
    place: dict,
    pending: dict,
    *,
    now: datetime | None = None,
    tzinfo=None,
) -> dict:
    """Finish post-write enrichment after the user picks a place."""
    now = now or datetime.now(timezone.utc)
    event = dict(pending.get("event") or {})
    arrive_by = pending.get("arrive_by") or event.get("start_time") or event.get("start")
    destination = normalized_location(place)
    location_written = False
    if destination and (event.get("event_id") or event.get("id")):
        try:
            update_event_location(user, event, destination)
            location_written = True
            event["location"] = destination
        except Exception:  # noqa: BLE001
            pass

    plan = None
    if destination and arrive_by:
        try:
            plan = run_travel(
                user, destination, arrive_by=arrive_by, now=now, tzinfo=tzinfo,
            )
        except Exception:  # noqa: BLE001
            plan = None

    if plan:
        _persist_event_travel(user, event, destination, plan, place)
        _warm_brief_travel_cache(user, destination, arrive_by, plan, tzinfo=tzinfo)

    if not plan:
        return {
            "reply": "travel_plan",
            "message": (
                f"Saved **{destination}** on your event"
                + (", but I couldn't compute travel yet. Share your location and ask again."
                   if destination else ".")
            ),
            "suggestions": [],
            "result": {"destination": destination, "location_written": location_written},
        }
    return {
        "reply": "travel_plan",
        "message": format_travel_reply(plan),
        "suggestions": travel_suggestions(plan),
        "result": plan,
        "travel": plan,
    }


def enrich_after_calendar_write(
    user,
    *,
    tool: str,
    payload: dict,
    result: dict | None,
    now: datetime | None = None,
    tzinfo=None,
) -> dict | None:
    """Epic E3 post-write travel enrichment.

    After a successful calendar create/update (including conflict-resolved time
    changes), detect a *confirmed* destination (location field, explicit place
    cue, or place-like title), resolve via Places, ask when ambiguous, and plan
    travel. Never geocodes person names or ambiguous appointment titles.

    Best-effort: never raises; returns ``None`` when not applicable.
    """
    if tool not in CALENDAR_TRAVEL_ENRICH_TOOLS:
        return None
    now = now or datetime.now(timezone.utc)
    event = _event_snapshot_from_write(tool, payload or {}, result)
    if not event.get("event_id"):
        return None

    decision = classify_event_destination(event)
    if decision["kind"] in ("none", "person"):
        return None
    if decision["kind"] == "ambiguous":
        return build_title_meaning_clarification(event, decision.get("label") or "")

    query = decision.get("query")
    if not query:
        return None

    location_written = False
    destination = (event.get("location") or "").strip()
    place = None
    places: list[dict] = []

    # Resolve / normalize via Places. Auto-apply only on high confidence.
    try:
        places = search_places(user, query)
        place = _pick_high_confidence_place(query, places)
    except Exception:  # noqa: BLE001
        places = []
        place = None

    if place:
        destination = normalized_location(place)
        existing = (event.get("location") or "").strip()
        if not existing or _norm(existing) != _norm(destination):
            try:
                update_event_location(user, event, destination)
                location_written = True
                event["location"] = destination
            except Exception:  # noqa: BLE001
                pass
    elif places:
        # Fuzzy / multiple matches — ask the user to choose.
        return build_after_write_place_selection(places, query, event)
    elif not destination:
        # No confirmed Places hit and no location field — never invent travel
        # from an unconfirmed title string.
        return None

    arrive_by = event.get("start_time")
    if not arrive_by or not destination:
        return None

    try:
        plan = run_travel(
            user, destination, arrive_by=arrive_by, now=now, tzinfo=tzinfo,
        )
    except Exception:  # noqa: BLE001 — missing origin / Maps error
        return {
            "destination": destination,
            "location_written": location_written,
            "place": slim_place(place) if place else None,
            "travel": None,
        }

    _persist_event_travel(user, event, destination, plan, place)
    _warm_brief_travel_cache(
        user, destination, arrive_by, plan, tzinfo=tzinfo,
    )
    return {
        "destination": destination,
        "location_written": location_written,
        "place": slim_place(place) if place else None,
        "travel": plan,
        "suggestions": travel_suggestions(plan),
        "summary": format_travel_reply(plan) if plan else None,
    }
