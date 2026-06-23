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

    # Weather has no OAuth -- it reuses the Maps API key. Override the
    # OAuth-based behaviors the same way the Maps connector does.
    def _api_key(self) -> str:
        key = current_app.config.get("GOOGLE_MAPS_API_KEY")
        if not key:
            raise MapsNotConfiguredError(
                "GOOGLE_MAPS_API_KEY is not configured (Weather reuses the Maps key)."
            )
        return key

    def validate_permissions(self) -> None:
        self._api_key()

    def connection_status(self) -> dict:
        configured = bool(current_app.config.get("GOOGLE_MAPS_API_KEY"))
        return {
            "service": "weather",
            "label": self.label,
            "description": "Current conditions and daily forecast via a server API key.",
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
        lat, lng, label = self._resolve_location(params.get("location"))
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
        return {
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

    def read_forecast(self, params: dict) -> dict:
        lat, lng, label = self._resolve_location(params.get("location"))
        days = min(int(params.get("days", 5) or 5), 10)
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
        return {"location": label, "days": out, "count": len(out)}
