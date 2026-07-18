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

import requests
from flask import current_app

from app.integrations.core.base_connector import READ, GoogleConnector
from app.integrations.core.permission_policy import IntegrationError, MapsNotConfiguredError

PLACES_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
CURRENT_URL = "https://weather.googleapis.com/v1/currentConditions:lookup"
FORECAST_URL = "https://weather.googleapis.com/v1/forecast/days:lookup"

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
    # A gentle prompt to refine to a specific area (only when we know the place).
    follow_up = f" Which area of {loc} are you looking for specifically?" if r.get("location") else ""
    return f"{base}.{follow_up}"


def summarize_forecast(r: dict) -> str:
    """A plain-English summary of a daily forecast (no raw JSON)."""
    loc = r.get("location") or "that location"
    days = r.get("days") or []
    if not days:
        return f"I couldn't find a forecast for {loc}."
    parts: list[str] = []
    for day in days:
        date = day.get("date") or "—"
        hi, lo = _deg(day.get("temp_max_c")), _deg(day.get("temp_min_c"))
        cond = (day.get("condition") or "").strip().lower()
        seg = date
        if hi and lo:
            seg += f": {lo}–{hi}"
        elif hi:
            seg += f": up to {hi}"
        if cond:
            seg += f", {cond}"
        parts.append(seg)
    return f"{len(days)}-day forecast for {loc}: " + "; ".join(parts) + "."


class WeatherConnector(GoogleConnector):
    key = "weather"
    label = "Weather"
    service_key = "weather"

    CAPABILITIES = [
        {"name": "current", "mode": READ,
         "description": "Current weather conditions for a place (a city name or 'lat,lng').",
         "params": {"location": "city/place name or 'lat,lng'"}},
        {"name": "forecast", "mode": READ,
         "description": "Daily weather forecast (up to 10 days) for a place.",
         "params": {"location": "city/place name or 'lat,lng'", "days": "int <= 10"}},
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
    def _resolve_location(self, value: str):
        """Return (lat, lng, label) from a 'lat,lng' string or a place name."""
        if not value:
            raise IntegrationError("'location' is required.")
        parts = value.split(",")
        if len(parts) == 2:
            try:
                return float(parts[0]), float(parts[1]), value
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

    def read_forecast(self, params: dict) -> dict:
        from app.models import CACHE_WEATHER, brief_cache

        location = (params.get("location") or "").strip()
        days = min(int(params.get("days", 5) or 5), 10)
        cache_key = f"forecast:{location.lower()}:{days}"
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
        result = {"location": label, "days": out, "count": len(out)}
        result["summary"] = summarize_forecast(result)
        ttl = current_app.config.get("BRIEF_CACHE_TTL_SECONDS", 900)
        brief_cache.cache_set(_SHARED_CACHE_SCOPE, CACHE_WEATHER, cache_key, result, ttl)
        return result
