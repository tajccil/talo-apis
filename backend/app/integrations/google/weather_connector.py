"""Google Weather connector (Google Maps Platform Weather API).

This is NOT per-user OAuth data: it reuses the same server-side
``GOOGLE_MAPS_API_KEY`` as the Maps connector (never sent to the browser). All
actions are read-only. The Weather API takes coordinates, so a place name is
resolved to lat/lng via the Places API first (the user may also pass 'lat,lng'
directly).

Requires the **Weather API** and **Places API (New)** enabled in the same Cloud
project as the Maps key.
"""
from __future__ import annotations

from datetime import date, timedelta

import requests
from flask import current_app

from app.integrations.core.base_connector import READ, GoogleConnector
from app.integrations.core.permission_policy import IntegrationError, MapsNotConfiguredError

PLACES_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"
CURRENT_URL = "https://weather.googleapis.com/v1/currentConditions:lookup"
FORECAST_URL = "https://weather.googleapis.com/v1/forecast/days:lookup"
HOURLY_URL = "https://weather.googleapis.com/v1/forecast/hours:lookup"

# Weather (unlike most connectors) isn't per-user data -- two users asking about
# the same place should share one cached answer, both to stay well under the
# Weather API's low daily quota and because a place name doesn't even need
# geocoding again on a hit. Reuses the generic (user_id, kind, cache_key) store
# the Daily Brief already relies on (app/models/brief_cache.py) with a fixed
# scope instead of a real user id.
_SHARED_CACHE_SCOPE = "_shared_weather"


def _deg(value) -> str | None:
    """Render a temperature as a rounded '18°C' string, or None."""
    if isinstance(value, (int, float)):
        return f"{round(value)}°C"
    return None


def summarize_current(r: dict) -> str:
    """A plain-English one-liner for current conditions (no raw JSON)."""
    loc = r.get("location") or "that location"
    temp = _deg(r.get("temperature_c"))
    cond = (r.get("condition") or "").strip().lower()
    if temp and cond:
        lead = f"The weather of {loc} is {temp} and {cond}"
    elif temp:
        lead = f"The weather of {loc} is {temp}"
    elif cond:
        lead = f"The weather of {loc} is {cond}"
    else:
        lead = f"Here's the current weather for {loc}"

    extras: list[str] = []
    feels = _deg(r.get("feels_like_c"))
    if feels and feels != temp:
        extras.append(f"feels like {feels}")
    humidity = r.get("humidity_percent")
    if isinstance(humidity, (int, float)):
        extras.append(f"humidity {round(humidity)}%")
    wind = r.get("wind_kph")
    if isinstance(wind, (int, float)):
        direction = r.get("wind_direction")
        extras.append(f"wind {round(wind)} km/h {direction}".strip())
    rain = r.get("precipitation_chance_percent")
    if isinstance(rain, (int, float)):
        extras.append(f"{round(rain)}% chance of rain")
    uv = r.get("uv_index")
    if isinstance(uv, (int, float)):
        extras.append(f"UV index {round(uv)}")

    base = f"{lead} ({', '.join(extras)})" if extras else lead
    # ponytail: never append "Which area of …?" — GPS/reverse-geocode/city
    # answers are already resolved; fake clarify caused the weather loop.
    return f"{base}."


def summarize_forecast(r: dict) -> str:
    """A plain-English summary of a daily forecast (no raw JSON)."""
    loc = r.get("location") or "that location"
    days = r.get("days") or []
    if not days:
        return f"I couldn't find a forecast for {loc}."
    scope = (r.get("scope") or "").strip().lower()
    parts: list[str] = []
    for day in days:
        date_s = day.get("date") or "—"
        hi, lo = _deg(day.get("temp_max_c")), _deg(day.get("temp_min_c"))
        cond = (day.get("condition") or "").strip().lower()
        seg = date_s
        if hi and lo:
            seg += f": {lo}–{hi}"
        elif hi:
            seg += f": up to {hi}"
        if cond:
            seg += f", {cond}"
        parts.append(seg)
    if scope == "tomorrow" and len(days) == 1:
        return f"Tomorrow in {loc}: " + parts[0].split(": ", 1)[-1] + "."
    if scope == "weekend":
        return f"Weekend forecast for {loc}: " + "; ".join(parts) + "."
    return f"{len(days)}-day forecast for {loc}: " + "; ".join(parts) + "."


def summarize_hourly(r: dict) -> str:
    """Plain-English hourly / remaining-today summary (focus-aware when trivial)."""
    loc = r.get("location") or "that location"
    hours = r.get("hours") or []
    if not hours:
        return f"I couldn't find an hourly forecast for {loc}."
    focus = (r.get("focus") or "").strip().lower()
    n = len(hours)

    def _hour_label(h: dict) -> str:
        return h.get("time_label") or h.get("hour") or "later"

    if focus == "rain":
        wet = [
            h for h in hours
            if isinstance(h.get("precipitation_chance_percent"), (int, float))
            and h["precipitation_chance_percent"] >= 30
        ]
        if not wet:
            return f"No meaningful rain expected in {loc} over the next {n} hours."
        peak = max(wet, key=lambda h: h["precipitation_chance_percent"])
        return (
            f"Rain possible later in {loc}: up to "
            f"{round(peak['precipitation_chance_percent'])}% around {_hour_label(peak)} "
            f"(next {n} hours)."
        )
    if focus == "temp":
        temps = [h["temperature_c"] for h in hours if isinstance(h.get("temperature_c"), (int, float))]
        if temps:
            return (
                f"In {loc} over the next {n} hours: about "
                f"{round(min(temps))}–{round(max(temps))}°C."
            )
    if focus == "humidity":
        hum = [h["humidity_percent"] for h in hours if isinstance(h.get("humidity_percent"), (int, float))]
        if hum:
            return (
                f"Humidity in {loc} over the next {n} hours: about "
                f"{round(min(hum))}–{round(max(hum))}%."
            )
    if focus == "wind":
        winds = [h["wind_kph"] for h in hours if isinstance(h.get("wind_kph"), (int, float))]
        if winds:
            return (
                f"Wind in {loc} over the next {n} hours: up to "
                f"{round(max(winds))} km/h."
            )

    # General remaining-today sketch: a few sample hours.
    samples = hours[:: max(1, n // 3)][:4]
    parts = []
    for h in samples:
        temp = _deg(h.get("temperature_c"))
        cond = (h.get("condition") or "").strip().lower()
        rain = h.get("precipitation_chance_percent")
        seg = _hour_label(h)
        if temp:
            seg += f" {temp}"
        if cond:
            seg += f", {cond}"
        if isinstance(rain, (int, float)):
            seg += f", {round(rain)}% rain"
        parts.append(seg)
    return f"Hourly for {loc} (next {n} h): " + "; ".join(parts) + "."


class WeatherConnector(GoogleConnector):
    key = "weather"
    label = "Weather"
    service_key = "weather"

    CAPABILITIES = [
        {"name": "current", "mode": READ,
         "description": "Current weather conditions for a place (a city name or 'lat,lng').",
         "params": {"location": "city/place name or 'lat,lng'"}},
        {"name": "hourly", "mode": READ,
         "description": "Hourly weather forecast for the remaining hours today (or near-term).",
         "params": {
             "location": "city/place name or 'lat,lng'",
             "hours": "int 1..48",
             "focus": "optional rain|temp|wind|humidity",
         }},
        {"name": "forecast", "mode": READ,
         "description": "Daily weather forecast (up to 10 days) for a place.",
         "params": {
             "location": "city/place name or 'lat,lng'",
             "days": "int <= 10",
             "scope": "optional tomorrow|weekend|weekday",
         }},
    ]

    # Weather has no OAuth -- it uses a server API key. Prefers its own
    # GOOGLE_WEATHER_API_KEY (so Weather can live on a different key/project than
    # Maps), falling back to GOOGLE_MAPS_API_KEY when that isn't set.
    def _api_key(self) -> str:
        key = current_app.config.get("GOOGLE_WEATHER_API_KEY") or current_app.config.get("GOOGLE_MAPS_API_KEY")
        if not key:
            raise MapsNotConfiguredError(
                "No weather API key configured (set GOOGLE_WEATHER_API_KEY, or "
                "GOOGLE_MAPS_API_KEY as a fallback)."
            )
        return key

    def validate_permissions(self, action: str | None = None) -> None:
        self._api_key()

    def connection_status(self) -> dict:
        configured = bool(current_app.config.get("GOOGLE_WEATHER_API_KEY")
                          or current_app.config.get("GOOGLE_MAPS_API_KEY"))
        return {
            "service": "weather",
            "label": self.label,
            "description": "Current conditions and daily forecast via a server API key.",
            "provider": self.provider,
            "requires_oauth": False,
            "connected": configured,
            "status": "available" if configured else "not_configured",
            "granted_scopes": [],
            "last_synced_at": None,
        }

    def disconnect(self) -> dict:
        return {"service": "weather", "disconnected": False,
                "message": "Weather uses a server API key; there is nothing per-user to disconnect."}

    # --- helpers ---
    def _label_for_coords(self, lat: float, lng: float) -> str | None:
        """Reverse-geocode for a short display label only (weather still uses lat/lng)."""
        try:
            resp = requests.get(
                GEOCODE_URL,
                params={"latlng": f"{lat},{lng}", "key": self._api_key()},
                timeout=10,
            )
            resp.raise_for_status()
            results = resp.json().get("results") or []
        except Exception:  # noqa: BLE001 — display label is advisory
            return None
        if not results:
            return None
        for result in results:
            by_type: dict[str, str] = {}
            for c in result.get("address_components") or []:
                name = c.get("long_name")
                if not name:
                    continue
                for t in c.get("types") or []:
                    by_type.setdefault(t, name)
            for key in (
                "neighborhood", "sublocality", "sublocality_level_1",
                "locality", "administrative_area_level_2",
            ):
                if by_type.get(key):
                    return by_type[key]
        addr = (results[0].get("formatted_address") or "").strip()
        return addr.split(",")[0].strip() or None

    def _resolve_location(self, value: str):
        """Return (lat, lng, label) from a 'lat,lng' string or a place name.

        Coordinates call Weather directly; reverse-geocode is display-only.
        A place name is resolved once via Places (single best match) — never
        treated as a "which area?" clarification loop.
        """
        if not value:
            raise IntegrationError("'location' is required.")
        parts = value.split(",")
        if len(parts) == 2:
            try:
                lat, lng = float(parts[0]), float(parts[1])
                label = self._label_for_coords(lat, lng) or value
                return lat, lng, label
            except ValueError:
                pass
        # Geocode the name via Places text search (same key as Maps).
        resp = requests.post(
            PLACES_SEARCH_URL,
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": self._api_key(),
                "X-Goog-FieldMask": "places.displayName,places.formattedAddress,places.location",
            },
            json={"textQuery": value, "maxResultCount": 1},
            timeout=15,
        )
        resp.raise_for_status()
        places = resp.json().get("places", [])
        if not places:
            raise IntegrationError(f"Could not find a location for '{value}'.")
        loc = places[0].get("location") or {}
        lat, lng = loc.get("latitude"), loc.get("longitude")
        if lat is None or lng is None:
            raise IntegrationError(f"No coordinates found for '{value}'.")
        label = (places[0].get("displayName") or {}).get("text") or value
        return lat, lng, label

    @staticmethod
    def _condition(cond) -> str | None:
        if not isinstance(cond, dict):
            return None
        return (cond.get("description") or {}).get("text") or cond.get("type")

    # --- reads ---
    def read_current(self, params: dict) -> dict:
        from app.models import CACHE_WEATHER, brief_cache

        location = (params.get("location") or "").strip()
        cache_key = f"current:{location.lower()}"
        cached = brief_cache.cache_get(_SHARED_CACHE_SCOPE, CACHE_WEATHER, cache_key)
        if cached is not None:
            return cached

        lat, lng, label = self._resolve_location(location)
        resp = requests.get(
            CURRENT_URL,
            params={
                "key": self._api_key(),
                "location.latitude": lat,
                "location.longitude": lng,
                "unitsSystem": "METRIC",
            },
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        wind = data.get("wind") or {}
        result = {
            "location": label,
            "temperature_c": (data.get("temperature") or {}).get("degrees"),
            "feels_like_c": (data.get("feelsLikeTemperature") or {}).get("degrees"),
            "humidity_percent": data.get("relativeHumidity"),
            "condition": self._condition(data.get("weatherCondition")),
            "wind_kph": (wind.get("speed") or {}).get("value"),
            "wind_direction": (wind.get("direction") or {}).get("cardinal"),
            "precipitation_chance_percent": ((data.get("precipitation") or {}).get("probability") or {}).get("percent"),
            "uv_index": data.get("uvIndex"),
        }
        # A ready-to-display sentence so any client shows plain English, not JSON.
        result["summary"] = summarize_current(result)
        ttl = current_app.config.get("BRIEF_CACHE_TTL_SECONDS", 900)
        brief_cache.cache_set(_SHARED_CACHE_SCOPE, CACHE_WEATHER, cache_key, result, ttl)
        return result

    @staticmethod
    def _filter_forecast_days(days: list[dict], scope: str | None) -> list[dict]:
        """Narrow a multi-day list to tomorrow / weekend / named weekday."""
        if not scope or not days:
            return days
        scope = scope.strip().lower()
        today = date.today()
        if scope == "tomorrow":
            want = (today + timedelta(days=1)).isoformat()
            matched = [d for d in days if d.get("date") == want]
            return matched or (days[1:2] if len(days) > 1 else days[:1])
        if scope == "weekend":
            out = []
            for d in days:
                try:
                    wd = date.fromisoformat(d["date"]).weekday()
                except (TypeError, ValueError, KeyError):
                    continue
                if wd >= 5:
                    out.append(d)
            return out or days
        # Named weekday ("friday") — keep matching day(s) in the window.
        weekdays = (
            "monday", "tuesday", "wednesday", "thursday",
            "friday", "saturday", "sunday",
        )
        if scope in weekdays:
            want = weekdays.index(scope)
            out = []
            for d in days:
                try:
                    if date.fromisoformat(d["date"]).weekday() == want:
                        out.append(d)
                except (TypeError, ValueError, KeyError):
                    continue
            return out or days
        return days

    def read_hourly(self, params: dict) -> dict:
        from app.models import CACHE_WEATHER, brief_cache

        location = (params.get("location") or "").strip()
        hours = min(max(int(params.get("hours", 18) or 18), 1), 48)
        focus = (params.get("focus") or "").strip().lower() or None
        cache_key = f"hourly:{location.lower()}:{hours}:{focus or '-'}"
        cached = brief_cache.cache_get(_SHARED_CACHE_SCOPE, CACHE_WEATHER, cache_key)
        if cached is not None:
            return cached

        lat, lng, label = self._resolve_location(location)
        resp = requests.get(
            HOURLY_URL,
            params={
                "key": self._api_key(),
                "location.latitude": lat,
                "location.longitude": lng,
                "hours": hours,
                "pageSize": min(hours, 24),
                "unitsSystem": "METRIC",
            },
            timeout=15,
        )
        resp.raise_for_status()
        out = []
        for h in resp.json().get("forecastHours", []):
            dt = h.get("displayDateTime") or {}
            hour = dt.get("hours")
            time_label = None
            if hour is not None:
                h12 = int(hour) % 12 or 12
                time_label = f"{h12} {'AM' if int(hour) < 12 else 'PM'}"
            wind = h.get("wind") or {}
            out.append({
                "hour": hour,
                "time_label": time_label,
                "temperature_c": (h.get("temperature") or {}).get("degrees"),
                "humidity_percent": h.get("relativeHumidity"),
                "condition": self._condition(h.get("weatherCondition")),
                "wind_kph": (wind.get("speed") or {}).get("value"),
                "precipitation_chance_percent": (
                    ((h.get("precipitation") or {}).get("probability") or {}).get("percent")
                ),
            })
        result = {
            "location": label, "hours": out, "count": len(out),
            "focus": focus, "granularity": "hourly",
        }
        result["summary"] = summarize_hourly(result)
        ttl = current_app.config.get("BRIEF_CACHE_TTL_SECONDS", 900)
        brief_cache.cache_set(_SHARED_CACHE_SCOPE, CACHE_WEATHER, cache_key, result, ttl)
        return result

    def read_forecast(self, params: dict) -> dict:
        from app.models import CACHE_WEATHER, brief_cache

        location = (params.get("location") or "").strip()
        days = min(int(params.get("days", 5) or 5), 10)
        scope = (params.get("scope") or "").strip().lower() or None
        cache_key = f"forecast:{location.lower()}:{days}:{scope or '-'}"
        cached = brief_cache.cache_get(_SHARED_CACHE_SCOPE, CACHE_WEATHER, cache_key)
        if cached is not None:
            return cached

        lat, lng, label = self._resolve_location(location)
        resp = requests.get(
            FORECAST_URL,
            params={
                "key": self._api_key(),
                "location.latitude": lat,
                "location.longitude": lng,
                "days": days,
            },
            timeout=15,
        )
        resp.raise_for_status()
        out = []
        for day in resp.json().get("forecastDays", []):
            d = day.get("displayDate") or {}
            date_str = None
            if d.get("year") and d.get("month") and d.get("day"):
                date_str = f"{d['year']:04d}-{d['month']:02d}-{d['day']:02d}"
            daytime = day.get("daytimeForecast") or {}
            out.append({
                "date": date_str,
                "temp_max_c": (day.get("maxTemperature") or {}).get("degrees"),
                "temp_min_c": (day.get("minTemperature") or {}).get("degrees"),
                "condition": self._condition(daytime.get("weatherCondition")),
            })
        out = self._filter_forecast_days(out, scope)
        result = {
            "location": label, "days": out, "count": len(out),
            "scope": scope, "granularity": "daily" if scope else "extended",
        }
        result["summary"] = summarize_forecast(result)
        ttl = current_app.config.get("BRIEF_CACHE_TTL_SECONDS", 900)
        brief_cache.cache_set(_SHARED_CACHE_SCOPE, CACHE_WEATHER, cache_key, result, ttl)
        return result
