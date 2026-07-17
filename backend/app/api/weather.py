"""Weather API — a thin internal endpoint over ``WeatherConnector``.

So non-chat clients (and the SPA) can fetch weather **without ever calling Google
directly**: the backend adds `GOOGLE_MAPS_API_KEY` server-side and returns clean
JSON. Errors degrade through the shared handler exactly like the chat tool path —
`MapsNotConfiguredError` → 503, `UpstreamServiceError` (e.g. the Weather API 403)
→ 502 — so the frontend/LLM never touch the provider or the key.

Reuses `WeatherConnector` (same code the daily brief and the chat `weather_*`
tools use); no provider logic is duplicated here.
"""
from __future__ import annotations

from flask import Blueprint, g, jsonify, request

from app.auth.session import login_required
from app.integrations.google.weather_connector import WeatherConnector

weather_bp = Blueprint("weather", __name__, url_prefix="/api/weather")

_TRUE = {"1", "true", "yes", "on"}


@weather_bp.get("")
@login_required
def get_weather():
    """Current conditions for ``?location=<city|lat,lng>``; pass ``?forecast=1``
    for a multi-day forecast instead (optional ``?days=<=10``)."""
    location = (request.args.get("location") or "").strip()
    if not location:
        return jsonify({
            "error": "bad_request",
            "message": "'location' query parameter is required (a city name or 'lat,lng').",
        }), 400

    if (request.args.get("forecast") or "").strip().lower() in _TRUE:
        params = {"location": location}
        days = request.args.get("days")
        if days:
            params["days"] = days
        result = WeatherConnector(g.current_user).execute_read_action("forecast", params)
    else:
        result = WeatherConnector(g.current_user).execute_read_action("current", {"location": location})

    return jsonify(result), 200
