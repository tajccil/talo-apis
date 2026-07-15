"""Phase 1: live-location store + forward geocode + nearby search.

These cover the new persistence layer (which the older test_location.py explicitly
did NOT have to assert against) plus the two new Maps read actions.
"""
from __future__ import annotations

import pytest

from app.integrations.google import maps_connector as mc
from app.integrations.google.maps_connector import MapsConnector
from app.models.user_location import UserLocation
from app.services import location_service


@pytest.fixture()
def user(make_user):
    return make_user(email="travel@example.com")


class _FakeResp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise AssertionError(f"HTTP {self.status_code}")


# --- location_service: store, read, context ---------------------------------
def test_save_and_get_latest_upserts_single_row(app, user, monkeypatch):
    # Reverse geocode is advisory; stub it so save doesn't hit the network.
    monkeypatch.setattr(
        mc.requests, "get",
        lambda *a, **k: _FakeResp({"status": "OK", "results": [
            {"formatted_address": "10 Main St, Springfield, IL, USA", "place_id": "p1"}]}),
    )

    first = location_service.save_location(user, {"lat": 39.78, "lng": -89.65}, accuracy=12)
    assert first["lat"] == 39.78 and first["address"].startswith("10 Main St")
    location_service.save_location(user, {"lat": 39.79, "lng": -89.66})

    # Upsert, not append: exactly one row per user.
    assert UserLocation.objects(user_id=str(user.id)).count() == 1
    latest = location_service.get_latest(user)
    assert (latest.lat, latest.lng) == (39.79, -89.66)


def test_save_location_rejects_bad_coords(app, user):
    assert location_service.save_location(user, {"lat": 999, "lng": 0}) is None
    assert location_service.save_location(user, "nonsense") is None
    assert UserLocation.objects(user_id=str(user.id)).count() == 0


def test_current_context_parses_city_country_and_freshness(app, user, monkeypatch):
    monkeypatch.setattr(
        mc.requests, "get",
        lambda *a, **k: _FakeResp({"status": "OK", "results": [
            {"formatted_address": "1 Marine Dr, Mumbai, Maharashtra 400002, India", "place_id": "p"}]}),
    )
    location_service.save_location(user, {"lat": 19.076, "lng": 72.8777}, timezone_name="Asia/Kolkata")

    ctx = location_service.current_context(user)
    assert ctx["available"] is True
    assert ctx["coords"] == "19.076,72.8777"
    assert ctx["country"] == "India"
    assert ctx["timezone"] == "Asia/Kolkata"
    assert ctx["is_fresh"] is True  # just saved


def test_context_when_never_shared(app, user):
    assert location_service.current_context(user) == {"available": False}


def test_coords_str_for(app, user, monkeypatch):
    monkeypatch.setattr(mc.requests, "get", lambda *a, **k: _FakeResp({"status": "ZERO_RESULTS", "results": []}))
    assert location_service.coords_str_for(user) is None
    location_service.save_location(user, {"lat": 1.0, "lng": 2.0})
    assert location_service.coords_str_for(user) == "1.0,2.0"


# --- MapsConnector.read_geocode (forward) -----------------------------------
def test_geocode_returns_coords(app, user, monkeypatch):
    captured = {}

    def fake_get(url, params=None, **k):
        captured["params"] = params
        return _FakeResp({"status": "OK", "results": [{
            "formatted_address": "Eiffel Tower, Paris, France",
            "place_id": "eiffel",
            "geometry": {"location": {"lat": 48.8584, "lng": 2.2945}},
        }]})

    monkeypatch.setattr(mc.requests, "get", fake_get)
    out = MapsConnector(user).read_geocode({"address": "Eiffel Tower"})
    assert out["found"] is True
    assert out["lat"] == 48.8584 and out["location"] == "48.8584,2.2945"
    assert captured["params"]["address"] == "Eiffel Tower"


def test_geocode_zero_results_is_not_found(app, user, monkeypatch):
    monkeypatch.setattr(mc.requests, "get", lambda *a, **k: _FakeResp({"status": "ZERO_RESULTS", "results": []}))
    out = MapsConnector(user).read_geocode({"address": "asdkjhaskjdh"})
    assert out["found"] is False and out["location"] is None


# --- MapsConnector.read_nearby ----------------------------------------------
def test_nearby_sorts_by_distance_and_flags_open(app, user, monkeypatch):
    def fake_post(url, headers=None, json=None, **k):
        # Assert we sent a distance-ranked bias around the given point.
        assert json["rankPreference"] == "DISTANCE"
        assert json["locationBias"]["circle"]["center"]["latitude"] == 19.076
        return _FakeResp({"places": [
            {"id": "far", "displayName": {"text": "Far Hospital"},
             "formattedAddress": "Far Rd", "rating": 4.1,
             "location": {"latitude": 19.10, "longitude": 72.90},
             "regularOpeningHours": {"openNow": True}},
            {"id": "near", "displayName": {"text": "Near Clinic"},
             "formattedAddress": "Near Rd", "rating": 4.8,
             "location": {"latitude": 19.078, "longitude": 72.879},
             "regularOpeningHours": {"openNow": False}},
        ]})

    monkeypatch.setattr(mc.requests, "post", fake_post)
    out = MapsConnector(user).read_nearby({"query": "hospital", "location": "19.076,72.8777"})
    assert out["count"] == 2
    # Nearest first regardless of the order Google returned them in.
    assert out["places"][0]["name"] == "Near Clinic"
    assert out["places"][0]["distance_km"] < out["places"][1]["distance_km"]
    assert out["places"][0]["open_now"] is False


def test_nearby_requires_location(app, user):
    with pytest.raises(Exception):
        MapsConnector(user).read_nearby({"query": "coffee"})


# --- API surface ------------------------------------------------------------
def test_location_ping_and_context_endpoints(app, client, user, auth_headers, monkeypatch):
    monkeypatch.setattr(mc.requests, "get", lambda *a, **k: _FakeResp({"status": "ZERO_RESULTS", "results": []}))
    h = auth_headers(user)

    r = client.post("/api/location/ping",
                    json={"lat": 51.5074, "lng": -0.1278, "accuracy": 8, "timezone": "Europe/London"},
                    headers=h)
    assert r.status_code == 200 and r.get_json()["ok"] is True

    r = client.get("/api/location", headers=h)
    body = r.get_json()
    assert body["available"] is True and body["coords"] == "51.5074,-0.1278"

    r = client.delete("/api/location", headers=h)
    assert r.get_json()["cleared"] is True
    assert client.get("/api/location", headers=h).get_json()["available"] is False


def test_location_ping_rejects_bad_body(app, client, user, auth_headers):
    r = client.post("/api/location/ping", json={"lat": 999, "lng": 0}, headers=auth_headers(user))
    assert r.status_code == 400
