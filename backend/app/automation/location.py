"""Resolving 'here' / 'my location' to the user's current coordinates.

The browser fetches the device position (with the user's permission) and sends
it per request; the backend uses it only to substitute a "here"-style token in a
maps query, then discards it. Nothing is stored: there is no location model, no
history, no background polling. See collect_service for the call site.
"""
from __future__ import annotations

import re

# Values the router/LLM may put in an origin/destination that mean "the user".
HERE_TOKENS = {
    "here", "from here", "my location", "my current location", "current location",
    "where i am", "where i'm", "this location", "my position", "near me", "my place",
    "current position", "present location", "my current position",
}

# Word-boundary cues in the raw message that imply a "here" location even when
# nothing was extracted (e.g. "how far is X from here", "weather near me").
_HERE_CUE_RE = re.compile(
    r"\b(from here|near me|my location|my current location|current location|"
    r"where i am|from where i am|my position|present location|around me|"
    r"weather here|here right now)\b",
    re.I,
)


def is_here_token(value) -> bool:
    return isinstance(value, str) and value.strip().lower().rstrip(".") in HERE_TOKENS


def message_implies_here(message: str) -> bool:
    return bool(_HERE_CUE_RE.search(message or ""))


# Trailing time-of-day phrases that are not part of a place name: "weather in
# Paris right now" -> "Paris", "forecast for London today" -> "London". Also
# catches a bare relative-time phrase with nothing else worth keeping, e.g. a
# hallucinated "location" of "tomorrow in the same time" -> "" (rejected below).
_TRAILING_TIME_RE = re.compile(
    r"\s*\b(?:right now|now|today|tonight|tomorrow|yesterday|currently|at the moment|"
    r"the same time|same time|this (?:week|weekend|morning|afternoon|evening)|"
    r"next (?:week|month|monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"mid-?morning|mid-?afternoon|late\s+morning|early\s+(?:morning|afternoon|evening)|"
    r"in the middle of (?:next )?week|last working day|"
    r"(?:this|next|last)\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"for (?:today|tomorrow|tonight|the week|this week)|"
    r"at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)?|"
    r"\d{1,2}(?::\d{2})?\s*(?:am|pm))\b.*$",
    re.I,
)

# Whole-value time / nonsense phrases that must never become a geocode query
# (INC-282 "mid-morning", WTH-005 "an empty location").
_NON_PLACE_RE = re.compile(
    r"^(?:an?\s+)?(?:empty\s+)?location$|"
    r"^(?:mid-?morning|mid-?afternoon|morning|afternoon|evening|night|noon|midnight|"
    r"today|tonight|tomorrow|yesterday|"
    r"this\s+(?:week|weekend|morning|afternoon|evening)|"
    r"next\s+(?:week|month)|"
    r"in the middle of (?:next )?week|"
    r"last working day(?:\s+of\s+this\s+month)?|"
    r"\d{1,2}(?::\d{2})?\s*(?:am|pm))$",
    re.I,
)


def clean_place_text(raw: str) -> str | None:
    """Strip trailing time-phrase noise from a candidate place name.

    Returns ``None`` when nothing place-like survives (e.g. the whole value was
    a relative-time phrase like "tomorrow in the same time"), so callers can
    treat it as still-missing instead of handing it to a geocoder. A "here"
    token (see ``is_here_token``) always passes through unchanged.
    """
    if not isinstance(raw, str):
        return None
    if is_here_token(raw):
        return raw
    t = raw.strip(" ?.!,")
    t = _TRAILING_TIME_RE.sub("", t).strip(" ?.!,")
    if not t or _NON_PLACE_RE.match(t):
        return None
    return t


def normalize_user_location(raw) -> dict | None:
    """Validate an untrusted ``{lat, lng}`` (or ``{latitude, longitude}``) payload.

    Returns ``{"lat": float, "lng": float}`` only for finite coordinates in
    range; anything malformed yields ``None`` so a bad body degrades to "no
    location" rather than poisoning a maps query.
    """
    if not isinstance(raw, dict):
        return None
    lat = raw.get("lat", raw.get("latitude"))
    lng = raw.get("lng", raw.get("longitude"))
    try:
        lat = float(lat)
        lng = float(lng)
    except (TypeError, ValueError):
        return None
    # NaN/inf are floats but never valid coordinates.
    if lat != lat or lng != lng or abs(lat) == float("inf") or abs(lng) == float("inf"):
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        return None
    return {"lat": lat, "lng": lng}


def coords_str(user_location: dict | None) -> str | None:
    """The ``"lat,lng"`` string the maps connector accepts as a waypoint."""
    if not user_location:
        return None
    return f"{user_location['lat']},{user_location['lng']}"
