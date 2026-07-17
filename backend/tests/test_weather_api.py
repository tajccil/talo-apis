"""Internal weather endpoint GET /api/weather.

Backend calls the provider server-side (never the frontend/LLM); the connector is
monkeypatched so no real Google call happens.
"""
from __future__ import annotations

import pytest

from app.api import weather as weather_api
from app.integrations.core.permission_policy import MapsNotConfiguredError, UpstreamServiceError


@pytest.fixture()
def user(make_user):
    return make_user(email="weather@example.com")


def _patch_connector(monkeypatch, fn):
    monkeypatch.setattr(weather_api.WeatherConnector, "execute_read_action", fn)


def test_requires_auth(client):
    assert client.get("/api/weather?location=Bengaluru").status_code == 401


def test_location_required(client, user, auth_headers):
    r = client.get("/api/weather", headers=auth_headers(user))
    assert r.status_code == 400
    assert r.get_json()["error"] == "bad_request"


def test_current_weather_ok(client, user, auth_headers, monkeypatch):
    calls = {}
    def fake(self, action, params):
        calls["action"], calls["params"] = action, params
        return {"location": params["location"], "condition": "Cloudy", "temperature_c": 24.0}
    _patch_connector(monkeypatch, fake)
    r = client.get("/api/weather?location=Bengaluru", headers=auth_headers(user))
    assert r.status_code == 200
    assert r.get_json()["condition"] == "Cloudy"
    assert calls["action"] == "current"
    assert calls["params"] == {"location": "Bengaluru"}


def test_forecast_routes_to_forecast_action(client, user, auth_headers, monkeypatch):
    calls = {}
    def fake(self, action, params):
        calls["action"], calls["params"] = action, params
        return {"days": []}
    _patch_connector(monkeypatch, fake)
    r = client.get("/api/weather?location=Bengaluru&forecast=1&days=5", headers=auth_headers(user))
    assert r.status_code == 200
    assert calls["action"] == "forecast"
    assert calls["params"] == {"location": "Bengaluru", "days": "5"}


def test_not_configured_degrades_to_503(client, user, auth_headers, monkeypatch):
    def boom(self, action, params):
        raise MapsNotConfiguredError("GOOGLE_MAPS_API_KEY is not configured.")
    _patch_connector(monkeypatch, boom)
    r = client.get("/api/weather?location=Bengaluru", headers=auth_headers(user))
    assert r.status_code == 503
    assert r.get_json()["error"] == "maps_not_configured"


def test_upstream_error_degrades_to_502(client, user, auth_headers, monkeypatch):
    """The exact production case: the Weather API 403 surfaces as a clean 502,
    never a 500 or a raw Google response."""
    def boom(self, action, params):
        raise UpstreamServiceError("Weather returned an error (403): blocked",
                                   provider="google", service="weather", upstream_status=403)
    _patch_connector(monkeypatch, boom)
    r = client.get("/api/weather?location=Bengaluru", headers=auth_headers(user))
    assert r.status_code == 502
    assert r.get_json()["error"] == "upstream_service_error"
