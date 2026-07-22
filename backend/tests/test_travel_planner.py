"""Phase 2: the calendar-aware travel planner reasoning.

Connectors are mocked — we're testing the composition/reasoning (origin & deadline
resolution, leave-by maths, traffic/weather advice), not Google itself.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.integrations.core.permission_policy import IntegrationError
from app.travel import travel_planner as tp

NOW = datetime(2026, 7, 15, 13, 0, tzinfo=timezone.utc)


@pytest.fixture()
def user(make_user):
    return make_user(email="planner@example.com")


def _mock_route(monkeypatch, *, duration="2520s", static="1800s", km=30.0, traffic=True):
    from app.integrations.google.maps_connector import MapsConnector

    def fake(self, action, params):
        assert action == "get_directions"
        return {
            "duration": duration, "duration_no_traffic": static,
            "duration_text": "42 min", "distance_km": km, "traffic_aware": traffic,
            "static_map_path": "/api/maps/static-map?polyline=abc",
        }

    monkeypatch.setattr(MapsConnector, "execute_read_action", fake)


def _mock_weather(monkeypatch, *, condition="Clear", chance=0):
    from app.integrations.google.weather_connector import WeatherConnector

    def fake(self, action, params):
        return {"location": params.get("location"), "condition": condition,
                "precipitation_chance_percent": chance, "summary": f"{condition} there."}

    monkeypatch.setattr(WeatherConnector, "execute_read_action", fake)


# --- explicit destination + deadline → a leave-by time ----------------------
def test_leave_by_is_arrive_minus_travel_minus_buffer(app, user, monkeypatch):
    _mock_route(monkeypatch)
    _mock_weather(monkeypatch)
    monkeypatch.setattr("app.services.location_service.coords_str_for", lambda u: "19.0,72.8")

    out = tp.plan_travel(
        user,
        {"destination": "Gateway of India", "arrive_by": "2026-07-15T15:00:00Z"},
        now=NOW, tzinfo=timezone.utc,
    )
    # 15:00 − 42 min travel − 10 min drive buffer = 14:08.
    assert out["leave_by"].startswith("2026-07-15T14:08")
    assert "2:08 PM" in out["summary"]
    assert out["heavy_traffic"] is True  # 2520 > 1800 * 1.2
    assert "heavier than usual" in out["summary"]


# --- calendar-anchored: no destination given → use the next event -----------
def test_anchors_to_next_calendar_event(app, user, monkeypatch):
    _mock_route(monkeypatch)
    _mock_weather(monkeypatch)
    monkeypatch.setattr("app.services.location_service.coords_str_for", lambda u: "19.0,72.8")
    monkeypatch.setattr(
        "app.calendar.calendar_aggregator.get_unified_events",
        lambda u, start=None, end=None: [
            {"title": "Train", "location": "Central Station",
             "start_time": "2026-07-15T15:00:00Z", "provider": "google"},
        ],
    )

    out = tp.plan_travel(user, {}, now=NOW, tzinfo=timezone.utc)
    assert out["destination"] == "Central Station"
    assert out["event"]["title"] == "Train"
    assert "You have Train at 3:00 PM" in out["summary"]
    assert out["leave_by"] is not None
    # "station" triggers the bigger head-start buffer (20 min, not 10).
    assert out["buffer_minutes"] == 20


# --- weather turns into travel advice ---------------------------------------
def test_rain_produces_leave_earlier_suggestion(app, user, monkeypatch):
    _mock_route(monkeypatch, traffic=False, duration="1800s", static="1800s")
    _mock_weather(monkeypatch, condition="Light rain", chance=70)
    monkeypatch.setattr("app.services.location_service.coords_str_for", lambda u: "19.0,72.8")

    out = tp.plan_travel(user, {"destination": "Airport"}, now=NOW, tzinfo=timezone.utc)
    assert any("rain" in s.lower() for s in out["suggestions"])
    # "airport" → the 2-hour head start advice.
    assert any("airport" in s.lower() for s in out["suggestions"])
    assert out["heavy_traffic"] is False


# --- no origin available → a friendly ask, not a crash ----------------------
def test_no_location_raises_friendly(app, user, monkeypatch):
    _mock_route(monkeypatch)
    monkeypatch.setattr("app.services.location_service.coords_str_for", lambda u: None)
    with pytest.raises(IntegrationError):
        tp.plan_travel(user, {"destination": "Somewhere"}, now=NOW, tzinfo=timezone.utc)


def test_no_destination_and_no_events_raises(app, user, monkeypatch):
    _mock_route(monkeypatch)
    monkeypatch.setattr("app.services.location_service.coords_str_for", lambda u: "19.0,72.8")
    monkeypatch.setattr("app.calendar.calendar_aggregator.get_unified_events",
                        lambda u, start=None, end=None: [])
    with pytest.raises(IntegrationError):
        tp.plan_travel(user, {}, now=NOW, tzinfo=timezone.utc)


# --- ETA-only when there's no deadline --------------------------------------
def test_eta_only_without_deadline(app, user, monkeypatch):
    _mock_route(monkeypatch, traffic=False, duration="1800s", static="1800s")
    _mock_weather(monkeypatch)
    monkeypatch.setattr("app.services.location_service.coords_str_for", lambda u: "19.0,72.8")

    out = tp.plan_travel(user, {"destination": "Office"}, now=NOW, tzinfo=timezone.utc)
    assert out["leave_by"] is None
    assert "42 min" in out["summary"]


# --- end-to-end through the real chat path (route → place confirm → plan) ---
def test_chat_flow_plans_a_trip_from_live_location(app, user, monkeypatch):
    """'take me to X' confirms the Places match, then plans from live location."""
    from app.automation import collect_service
    from app.integrations.google.maps_connector import MapsConnector
    from app.services import location_service

    def fake_maps(self, action, params):
        if action == "search_places":
            return {
                "query": params.get("query"),
                "places": [{
                    "place_id": "places/goi",
                    "name": "Gateway of India",
                    "address": "Apollo Bandar, Mumbai",
                }],
                "count": 1,
            }
        if action == "get_directions":
            return {"duration": "2520s", "duration_no_traffic": "2400s",
                    "duration_text": "42 min", "distance_km": 30.0, "traffic_aware": True}
        if action == "reverse_geocode":
            return {"address": "Marine Drive, Mumbai, India", "found": True}
        return {}

    monkeypatch.setattr(MapsConnector, "execute_read_action", fake_maps)
    from app.integrations.google.weather_connector import WeatherConnector
    monkeypatch.setattr(WeatherConnector, "execute_read_action",
                        lambda self, a, p: {"condition": "Clear", "precipitation_chance_percent": 0,
                                            "summary": "Clear."})
    monkeypatch.setattr(
        "app.calendar.calendar_aggregator.get_unified_events",
        lambda u, start=None, end=None: [],
    )
    location_service.save_location(user, {"lat": 18.94, "lng": 72.82})

    r1 = collect_service.collect(user, app.config, "take me to Gateway of India", state={})
    assert r1["reply"] == "place_confirm"
    r2 = collect_service.collect(user, app.config, "yes", state=r1["state"])
    assert r2["reply"] == "travel_plan"
    summary = r2.get("message") or ""
    assert "Gateway of India" in summary and ("42 min" in summary or "minute" in summary.lower())
