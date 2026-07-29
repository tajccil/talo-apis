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

# Explicit "use my device location" — overrides a prior weather city in context.
_CURRENT_LOCATION_OVERRIDE_RE = re.compile(
    r"\b(?:my\s+(?:current\s+)?location|current\s+location|near\s+me|"
    r"where\s+i\s+am|from\s+here|use\s+my\s+(?:current\s+)?location)\b",
    re.I,
)

# Weather follow-ups that reuse the previous weather place (no new city named).
# Trailing temporal words ("later today", "at 6 PM") are allowed — location.py
# strips those for geocode, and weather_time_scope maps them to granularity.
_WEATHER_FOLLOWUP_RE = re.compile(
    r"^\s*(?:"
    r"how\s+about\s+(?:tomorrow|today|tonight|this\s+weekend|the\s+weekend)|"
    r"what\s+about\s+(?:tomorrow|today|tonight|the\s+weekend|weekend)|"
    r"(?:and\s+)?(?:tomorrow|today|tonight|weekend)\??|"
    r"will\s+it\s+(?:rain|snow|stop\s+raining|get\s+(?:hotter|colder|cooler|warmer)|"
    r"be\s+(?:sunny|cloudy|cold|hot|warm|humid)).*|"
    r"(?:is\s+it\s+going\s+to|does\s+it)\s+rain.*|"
    r"any\s+(?:rain|snow|storm).*|"
    r"(?:should\s+i\s+)?(?:carry|bring|take)\s+(?:an?\s+)?umbrella.*|"
    r"(?:umbrella|jacket)\s*(?:needed|required)?|"
    r"how\s+(?:humid|hot|cold|windy)\b.*|"
    r"same\s+(?:place|location|city)?"
    r")\s*[?.!]?\s*$",
    re.I,
)

# Temporal → forecast granularity. More-specific phrases first.
_WX_EXTENDED_RE = re.compile(
    r"\b(?:next\s+week|next\s+\d+\s+days?|(?:a\s+)?(?:5|7|10)[\s-]?day|"
    r"multi[\s-]?day|extended\s+forecast|week\s+ahead)\b",
    re.I,
)
_WX_WEEKEND_RE = re.compile(r"\b(?:this\s+)?weekend\b", re.I)
_WX_WEEKDAY_RE = re.compile(
    r"\b(?:this\s+|next\s+)?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)s?\b",
    re.I,
)
_WX_TOMORROW_RE = re.compile(r"\btomorrow\b", re.I)
_WX_HOURLY_RE = re.compile(
    r"\b(?:"
    r"later\s+today|rest\s+of\s+(?:the\s+)?day|rest\s+of\s+today|"
    r"this\s+(?:morning|afternoon|evening)|tonight|"
    r"at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)|"
    r"\d{1,2}(?::\d{2})?\s*(?:am|pm)"
    r")\b|"
    r"\b(?:should\s+i\s+)?(?:carry|bring|take)\s+(?:an?\s+)?umbrella\b|"
    r"\bumbrella\b|"
    r"\b(?:stop\s+raining|get\s+(?:hotter|colder|cooler|warmer)|humid\s+later|"
    r"any\s+rain|will\s+it\s+rain|going\s+to\s+rain)\b",
    re.I,
)
_WX_CURRENT_RE = re.compile(
    r"\b(?:right\s+now|currently|at\s+the\s+moment|(?:^|\s)now(?:\s|$))\b",
    re.I,
)
_WX_FOCUS_RAIN_RE = re.compile(
    r"\b(?:rain|raining|umbrella|precipitat|storm|drizzle|shower)\b", re.I,
)
_WX_FOCUS_TEMP_RE = re.compile(
    r"\b(?:hot|cold|cool|warm|temperature|degrees?|hotter|colder|cooler)\b", re.I,
)
_WX_FOCUS_WIND_RE = re.compile(r"\b(?:wind|windy|breeze|gust)\b", re.I)
_WX_FOCUS_HUMID_RE = re.compile(r"\b(?:humid|humidity|muggy)\b", re.I)

# After a location-permission / resolution failure — retry, don't re-parse as city.
_LOCATION_REPAIR_RE = re.compile(
    r"^\s*(?:"
    r"(?:i\s+)?(?:have\s+)?(?:already\s+)?(?:enabled|allowed|gave|given|granted)\s+"
    r"(?:(?:my|the)\s+)?location(?:\s+(?:access|permission|permissions))?|"
    r"(?:i\s+)?(?:turned\s+on|switched\s+on)\s+location|"
    r"use\s+my\s+location|"
    r"try\s+(?:again|my\s+location)|"
    r"yes(?:\s+please)?|"
    r"ok(?:ay)?"
    r")\s*[?.!]?\s*$",
    re.I,
)

# Affirms the place we already have — must resume weather, not reverse-geocode.
_LOCATION_AFFIRM_RE = re.compile(
    r"^\s*(?:"
    r"exactly(?:\s+that)?|"
    r"(?:yes[,.]?\s+)?(?:that'?s|this\s+is)\s+(?:it|my\s+location|correct|right)|"
    r"that\s+is\s+my\s+location|"
    r".{0,40}\bis\s+my\s+location|"
    r"use\s+that|"
    r"(?:that'?s|this\s+is)\s+(?:fine|good|ok(?:ay)?)"
    r")\s*[?.!]?\s*$",
    re.I,
)

# Bare demand for weather after a near-miss clarify — answer with best location.
_BARE_WEATHER_DEMAND_RE = re.compile(
    r"^\s*(?:just\s+)?(?:tell|give|show)\s+me\s+the\s+weather(?:\s+please)?\s*[?.!]?\s*$",
    re.I,
)

# Capability question about auto-detect — explain, don't invent GPS or ask city loop.
_LOCATION_DETECT_Q_RE = re.compile(
    r"\b(?:can'?t|cannot|can|could)\s+you\s+(?:detect|find|get|see|know|pick)\s+"
    r"(?:(?:it|my\s+location|where\s+i\s+am)\b)|"
    r"\b(?:detect|find)\s+my\s+location\b|"
    r"\bwhy\s+(?:can'?t|cannot)\s+you\s+(?:detect|find|get)\b",
    re.I,
)


def is_here_token(value) -> bool:
    return isinstance(value, str) and value.strip().lower().rstrip(".") in HERE_TOKENS


def message_implies_here(message: str) -> bool:
    return bool(_HERE_CUE_RE.search(message or ""))


def message_wants_current_location(message: str) -> bool:
    """True when the user explicitly asks for device/current location (overrides
    a previous weather city)."""
    return bool(_CURRENT_LOCATION_OVERRIDE_RE.search(message or ""))


def is_weather_followup(message: str) -> bool:
    """Bare weather continuation ("How about tomorrow?", "Will it rain?")."""
    return bool(_WEATHER_FOLLOWUP_RE.match((message or "").strip()))


def weather_focus(message: str) -> str | None:
    """Optional answer focus: rain / temp / wind / humidity."""
    text = message or ""
    if _WX_FOCUS_RAIN_RE.search(text):
        return "rain"
    if _WX_FOCUS_TEMP_RE.search(text):
        return "temp"
    if _WX_FOCUS_WIND_RE.search(text):
        return "wind"
    if _WX_FOCUS_HUMID_RE.search(text):
        return "humidity"
    return None


def weather_time_scope(message: str) -> dict:
    """Map a weather ask to forecast granularity + connector params.

    Returns keys: ``granularity`` (current|hourly|daily|extended),
    ``time_scope`` (label), optional ``hours`` / ``days`` / ``scope`` / ``focus``.
    """
    text = message or ""
    focus = weather_focus(text)
    base = {"focus": focus} if focus else {}

    if _WX_EXTENDED_RE.search(text):
        days = 7
        m = re.search(r"\b(?:next\s+)?(\d+)\s+days?\b", text, re.I)
        if m:
            days = min(max(int(m.group(1)), 2), 10)
        elif re.search(r"\b5[\s-]?day\b", text, re.I):
            days = 5
        return {**base, "granularity": "extended", "time_scope": "extended",
                "days": days, "tool": "weather_forecast"}

    if _WX_WEEKEND_RE.search(text):
        return {**base, "granularity": "daily", "time_scope": "weekend",
                "days": 7, "scope": "weekend", "tool": "weather_forecast"}

    wd = _WX_WEEKDAY_RE.search(text)
    if wd and not _WX_TOMORROW_RE.search(text):
        day = re.sub(r"^(?:this|next)\s+", "", wd.group(0), flags=re.I).strip().lower().rstrip("s")
        return {**base, "granularity": "daily", "time_scope": day,
                "days": 7, "scope": day, "tool": "weather_forecast"}

    if _WX_TOMORROW_RE.search(text):
        # "tomorrow morning/night" still daily-tomorrow; hourly only if a clock time.
        if re.search(r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm)\b", text, re.I):
            return {**base, "granularity": "hourly", "time_scope": "tomorrow",
                    "hours": 48, "tool": "weather_hourly"}
        return {**base, "granularity": "daily", "time_scope": "tomorrow",
                "days": 2, "scope": "tomorrow", "tool": "weather_forecast"}

    if _WX_HOURLY_RE.search(text):
        hours = 18  # remaining today, generous
        if re.search(r"\btonight\b", text, re.I):
            hours = 12
        elif re.search(r"\bstop\s+raining\b", text, re.I):
            hours = 6
        return {**base, "granularity": "hourly", "time_scope": "today_remaining",
                "hours": hours, "tool": "weather_hourly"}

    if _WX_CURRENT_RE.search(text):
        return {**base, "granularity": "current", "time_scope": "now",
                "tool": "weather_current"}

    # No temporal cue — leave routing alone (caller keeps detected tool).
    return {**base, "granularity": None, "time_scope": None, "tool": None}


def weather_tool_for(message: str) -> str | None:
    """Tool name when the message carries a temporal/focus cue; else None."""
    return weather_time_scope(message).get("tool")


def is_location_repair(message: str) -> bool:
    """User says they enabled permission / wants a retry after a location fail."""
    return bool(_LOCATION_REPAIR_RE.match((message or "").strip()))


def is_location_affirmation(message: str) -> bool:
    """User affirms the resolved place ("exactly", "that's my location", …)."""
    return bool(_LOCATION_AFFIRM_RE.match((message or "").strip()))


def is_bare_weather_demand(message: str) -> bool:
    """'Just tell me the weather' — force completion with best available place."""
    return bool(_BARE_WEATHER_DEMAND_RE.match((message or "").strip()))


def is_location_detect_question(message: str) -> bool:
    """Asks whether/why we can auto-detect location — not a new place search."""
    return bool(_LOCATION_DETECT_Q_RE.search(message or ""))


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

# Sentence fragments wrongly captured as cities ("How is the", "Can you tell me the").
# A candidate that is ONLY these filler words is never a place.
_FILLER_WORDS = {
    "a", "an", "the", "my", "your", "our", "me", "you", "us", "i", "we",
    "what", "whats", "what's", "how", "hows", "how's", "when", "where", "why",
    "which", "who", "can", "could", "would", "will", "please", "tell", "show",
    "give", "get", "check", "know", "say", "do", "does", "did", "is", "are",
    "was", "were", "be", "been", "of", "for", "to", "in", "at", "on", "about",
    "and", "or", "just", "also", "like", "want", "need", "looking",
}


def _is_filler_place(text: str) -> bool:
    words = re.findall(r"[A-Za-z']+", text or "")
    return bool(words) and all(w.lower() in _FILLER_WORDS for w in words)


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
    if not t or _NON_PLACE_RE.match(t) or _is_filler_place(t):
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
