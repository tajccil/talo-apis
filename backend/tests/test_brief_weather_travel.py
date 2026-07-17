"""US-E3-API-2 — weather + travel enrichment on the Daily Brief.

Mocks the WeatherConnector / travel planner (never hits Google), pins the tz to
UTC, and covers: population, graceful degradation on missing config / timeout,
travel only for a located next event, and the per-user/day cache.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
import requests

from app.brief import brief_service
from app.integrations.core.permission_policy import MapsNotConfiguredError
from app.integrations.google.weather_connector import WeatherConnector
from app.services import location_service
from app.travel import travel_planner

_WEATHER = {"location": "19.0,72.8", "condition": "Cloudy", "temperature_c": 24.0,
            "precipitation_chance_percent": 20}


def _event(title, start_iso, **extra):
    return {"id": extra.get("id", title.lower().replace(" ", "-")), "title": title,
            "start_time": start_iso, "end_time": extra.get("end_time"),
            "location": extra.get("location"), "provider": "google"}


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


@pytest.fixture(autouse=True)
def _utc(app):
    app.config["DEFAULT_TIMEZONE"] = "UTC"


@pytest.fixture()
def user(make_user):
    u = make_user(email="brief-wt@example.com")
    location_service.save_location(u, {"lat": 19.0, "lng": 72.8})  # origin for weather/travel
    return u


def _no_events(monkeypatch):
    monkeypatch.setattr(brief_service.calendar_aggregator, "get_unified_events",
                        lambda u, s, e: [])


def _events(monkeypatch, evs):
    monkeypatch.setattr(brief_service.calendar_aggregator, "get_unified_events",
                        lambda u, s, e: evs)


# --- weather ---------------------------------------------------------------
def test_brief_includes_weather_when_location_available(app, user, auth_headers, client, monkeypatch):
    _no_events(monkeypatch)
    monkeypatch.setattr(WeatherConnector, "execute_read_action", lambda self, a, p: dict(_WEATHER))
    body = client.get("/api/brief/daily", headers=auth_headers(user)).get_json()
    assert body["weather"]["condition"] == "Cloudy"
    assert body["weather"]["temperature_c"] == 24.0


def test_brief_weather_null_when_maps_not_configured(app, user, auth_headers, client, monkeypatch):
    _no_events(monkeypatch)
    def boom(self, a, p):
        raise MapsNotConfiguredError("GOOGLE_MAPS_API_KEY is not configured.")
    monkeypatch.setattr(WeatherConnector, "execute_read_action", boom)
    r = client.get("/api/brief/daily", headers=auth_headers(user))
    assert r.status_code == 200
    assert r.get_json()["weather"] is None


def test_brief_weather_null_on_upstream_timeout(app, user, auth_headers, client, monkeypatch):
    _no_events(monkeypatch)
    def timeout(self, a, p):
        raise requests.exceptions.Timeout("read timed out")
    monkeypatch.setattr(WeatherConnector, "execute_read_action", timeout)
    r = client.get("/api/brief/daily", headers=auth_headers(user))
    assert r.status_code == 200
    assert r.get_json()["weather"] is None


def test_brief_weather_cached_on_second_call(app, user, auth_headers, client, monkeypatch):
    _no_events(monkeypatch)
    calls = {"n": 0}
    def counted(self, a, p):
        calls["n"] += 1
        return dict(_WEATHER)
    monkeypatch.setattr(WeatherConnector, "execute_read_action", counted)
    client.get("/api/brief/daily", headers=auth_headers(user))
    client.get("/api/brief/daily", headers=auth_headers(user))
    assert calls["n"] == 1  # second call served from the per-user/day cache


def test_brief_weather_refetched_when_cache_expired(app, user, auth_headers, client, monkeypatch):
    """A stale cache row is a miss -> the connector is called again."""
    _no_events(monkeypatch)
    calls = {"n": 0}
    monkeypatch.setattr(WeatherConnector, "execute_read_action",
                        lambda self, a, p: calls.__setitem__("n", calls["n"] + 1) or dict(_WEATHER))
    client.get("/api/brief/daily", headers=auth_headers(user))
    # Expire every cached row, then call again.
    from app.models import BriefCache
    for row in BriefCache.objects():
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        row.save()
    client.get("/api/brief/daily", headers=auth_headers(user))
    assert calls["n"] == 2


# --- travel ----------------------------------------------------------------
def test_brief_travel_shown_for_next_location_event(app, user, auth_headers, client, monkeypatch):
    now = datetime.now(timezone.utc)
    later = min(now + timedelta(hours=2), now.replace(hour=23, minute=59, second=0, microsecond=0))
    _events(monkeypatch, [_event("Board meeting", _iso(later), location="HQ Tower")])
    monkeypatch.setattr(WeatherConnector, "execute_read_action", lambda self, a, p: None)
    monkeypatch.setattr(travel_planner, "plan_travel",
                        lambda u, params, now=None, tzinfo=None: {
                            "destination": "HQ Tower", "duration_text": "30 min", "distance_km": 12.4})
    body = client.get("/api/brief/daily", headers=auth_headers(user)).get_json()
    assert body["travel"]["destination"] == "HQ Tower"
    assert body["travel"]["distance_km"] == 12.4


def test_brief_travel_null_when_no_location_events(app, user, auth_headers, client, monkeypatch):
    now = datetime.now(timezone.utc)
    later = min(now + timedelta(hours=2), now.replace(hour=23, minute=59, second=0, microsecond=0))
    _events(monkeypatch, [_event("Focus time", _iso(later))])  # no location
    monkeypatch.setattr(WeatherConnector, "execute_read_action", lambda self, a, p: None)
    called = {"n": 0}
    monkeypatch.setattr(travel_planner, "plan_travel",
                        lambda *a, **k: called.__setitem__("n", called["n"] + 1) or {})
    body = client.get("/api/brief/daily", headers=auth_headers(user)).get_json()
    assert body["travel"] is None
    assert called["n"] == 0  # planner never invoked without a located event
