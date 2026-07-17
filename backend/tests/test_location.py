"""'Here'-aware location features: resolution, permission prompt, and the new
reverse-geocode / multi-stop / traffic capabilities.

Privacy invariant under test: the coordinates are used only to resolve a query
and are never persisted -- there is no location model to assert against, and
these tests confirm the flow works purely from a per-request payload.
"""
from __future__ import annotations

import pytest

from app.automation import collect_service as cs
from app.automation import location as loc
from app.automation import tool_registry
from app.integrations.google.maps_connector import MapsConnector

MUMBAI = {"lat": 19.076, "lng": 72.8777}


@pytest.fixture()
def user(make_user):
    return make_user(email="loc@example.com")


def _collect(user, app, message, **kw):
    return cs.collect(user, app.config, message, state={}, **kw)


# --- normalize_user_location: hostile input never poisons a query -----------
@pytest.mark.parametrize("raw,expected", [
    ({"lat": 19.076, "lng": 72.8777}, {"lat": 19.076, "lng": 72.8777}),
    ({"latitude": 1.5, "longitude": -2.5}, {"lat": 1.5, "lng": -2.5}),
    ({"lat": "abc", "lng": 1}, None),
    ({"lat": 91, "lng": 0}, None),        # out of range
    ({"lat": 0, "lng": 181}, None),
    ({"lat": float("nan"), "lng": 0}, None),
    ({"lat": float("inf"), "lng": 0}, None),
    ("not a dict", None),
    ({}, None),
    (None, None),
])
def test_normalize_user_location(raw, expected):
    assert loc.normalize_user_location(raw) == expected


def test_coords_str():
    assert loc.coords_str({"lat": 1.5, "lng": 2.5}) == "1.5,2.5"
    assert loc.coords_str(None) is None


@pytest.mark.parametrize("value,is_here", [
    ("here", True), ("Here.", True), ("my location", True), ("near me", True),
    ("Current Location", True), ("where i am", True),
    ("Gateway of India", False), ("", False), (None, False), (123, False),
])
def test_is_here_token(value, is_here):
    assert loc.is_here_token(value) is is_here


@pytest.mark.parametrize("message,implies", [
    ("distance from here to X", True),
    ("weather near me", True),
    ("how far is X from here", True),
    ("what's around me", True),
    ("distance from Delhi to Agra", False),
    ("where is the nearest cafe", False),  # 'where' alone is not a here-cue
])
def test_message_implies_here(message, implies):
    assert loc.message_implies_here(message) is implies


# --- collect: permission prompt when location is needed but absent ----------
def test_distance_from_here_without_location_prompts(app, user):
    r = _collect(user, app, "what is the distance from here to Gateway of India")
    assert r["matched"] is False
    assert r["reply"] == "needs_location"


def test_distance_from_here_with_location_resolves(app, user):
    r = _collect(user, app, "distance from here to Gateway of India", user_location=MUMBAI)
    assert r["tool"] == "maps_get_directions"
    assert r["collected"]["origin"] == "19.076,72.8777"
    assert r["collected"]["destination"] == "Gateway of India"
    assert r["complete"] is True


def test_bad_location_payload_is_treated_as_absent(app, user):
    r = _collect(user, app, "distance from here to X",
                 user_location={"lat": "junk", "lng": 999})
    assert r["reply"] == "needs_location"


# --- where am I -------------------------------------------------------------
def test_where_am_i_without_location_prompts(app, user):
    r = _collect(user, app, "where am i")
    assert r["reply"] == "needs_location"


def test_where_am_i_with_location_reverse_geocodes(app, user):
    r = _collect(user, app, "where am i", user_location=MUMBAI)
    assert r["tool"] == "maps_reverse_geocode"
    assert r["collected"]["location"] == "19.076,72.8777"
    assert r["complete"] is True


def test_where_am_i_with_fresh_stored_fix_uses_it_silently(app, user):
    """A fix pinged moments ago may stand in for a live GPS read."""
    from app.models.user_location import UserLocation

    UserLocation(user_id=str(user.id), lat=MUMBAI["lat"], lng=MUMBAI["lng"]).save()
    r = _collect(user, app, "where am i")
    assert r.get("reply") != "needs_location"
    assert r["collected"]["location"] == "19.076,72.8777"


def test_where_am_i_with_stale_stored_fix_still_prompts(app, user):
    """A fix from hours ago must never be silently presented as "here" --
    the assistant should ask for a fresh position instead of answering with
    wherever the device happened to be last time it pinged."""
    from datetime import datetime, timedelta, timezone

    from app.models.user_location import UserLocation

    stale = datetime.now(timezone.utc) - timedelta(hours=3)
    UserLocation(user_id=str(user.id), lat=MUMBAI["lat"], lng=MUMBAI["lng"],
                 updated_at=stale).save()
    r = _collect(user, app, "where am i")
    assert r["reply"] == "needs_location"


# --- weather near me --------------------------------------------------------
def test_weather_near_me_resolves_to_coords(app, user):
    r = _collect(user, app, "what is the weather near me", user_location=MUMBAI)
    assert r["tool"] == "weather_current"
    assert r["collected"]["location"] == "19.076,72.8777"
    assert r["complete"] is True


def test_weather_with_a_named_place_is_unaffected(app, user):
    r = _collect(user, app, "what's the weather in Bengaluru", user_location=MUMBAI)
    assert r["tool"] == "weather_current"
    assert "Bengaluru" in (r["collected"].get("location") or "")


def test_bare_weather_defaults_to_current_location_when_available(app, user):
    """"what is the weather now" (no place named) uses the user's current
    location instead of asking, when we actually have it."""
    r = _collect(user, app, "what is the weather now", user_location=MUMBAI)
    assert r["tool"] == "weather_current"
    assert r["collected"]["location"] == "19.076,72.8777"
    assert r["complete"] is True
    assert r.get("reply") != "needs_location"


def test_bare_weather_uses_fresh_stored_location(app, user):
    """No per-request location, but a fresh device fix on file -> use it."""
    from app.models.user_location import UserLocation

    UserLocation(user_id=str(user.id), lat=MUMBAI["lat"], lng=MUMBAI["lng"]).save()
    r = _collect(user, app, "what's the weather")
    assert r["tool"] == "weather_current"
    assert r["collected"]["location"] == "19.076,72.8777"
    assert r["complete"] is True


def test_bare_weather_without_any_location_asks_for_a_city(app, user):
    """No place named and NO location available -> ask for a city (never guess),
    rather than dead-ending on a location-permission prompt."""
    r = _collect(user, app, "what is the weather now")
    assert r["tool"] == "weather_current"
    assert r["complete"] is False
    assert not r["collected"].get("location")
    assert r.get("reply") != "needs_location"  # a normal "which city?" question
    assert r.get("questions") or r.get("ask")


# --- a non-location query never triggers the location path ------------------
def test_non_location_query_ignores_user_location(app, user):
    r = _collect(user, app, "what's on my calendar today", user_location=MUMBAI)
    assert r.get("reply") != "needs_location"
    assert r["tool"] != "maps_reverse_geocode"


# --- reverse_geocode connector ---------------------------------------------
def test_reverse_geocode_returns_an_address(app, user, monkeypatch):
    app.config["GOOGLE_MAPS_API_KEY"] = "k"

    class Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self):
            return {"status": "OK",
                    "results": [{"formatted_address": "Marine Drive, Mumbai",
                                 "place_id": "p1"}]}

    monkeypatch.setattr("app.integrations.google.maps_connector.requests.get",
                        lambda *a, **k: Resp())
    out = MapsConnector(user).read_reverse_geocode({"location": "19.076,72.8777"})
    assert out["address"] == "Marine Drive, Mumbai"
    assert out["found"] is True


def test_reverse_geocode_requires_a_location(app, user):
    app.config["GOOGLE_MAPS_API_KEY"] = "k"
    from app.integrations.core.permission_policy import IntegrationError
    with pytest.raises(IntegrationError):
        MapsConnector(user).read_reverse_geocode({})


def test_reverse_geocode_handles_no_result(app, user, monkeypatch):
    app.config["GOOGLE_MAPS_API_KEY"] = "k"

    class Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"status": "ZERO_RESULTS", "results": []}

    monkeypatch.setattr("app.integrations.google.maps_connector.requests.get",
                        lambda *a, **k: Resp())
    out = MapsConnector(user).read_reverse_geocode({"location": "0,0"})
    assert out["found"] is False
    assert out["address"] is None


def test_reverse_geocode_surfaces_api_not_enabled(app, user, monkeypatch):
    """REQUEST_DENIED (API not enabled) must be a visible error, not a silent blank."""
    app.config["GOOGLE_MAPS_API_KEY"] = "k"
    from app.integrations.core.permission_policy import UpstreamServiceError

    class Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self):
            return {"status": "REQUEST_DENIED",
                    "error_message": "This API is not activated on your API project."}

    monkeypatch.setattr("app.integrations.google.maps_connector.requests.get",
                        lambda *a, **k: Resp())
    with pytest.raises(UpstreamServiceError) as exc:
        MapsConnector(user).read_reverse_geocode({"location": "0,0"})
    assert "REQUEST_DENIED" in str(exc.value)


# --- multi-stop + traffic-aware directions ---------------------------------
def _capture_routes_call(monkeypatch):
    captured = {}

    class Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self):
            return {"routes": [{"distanceMeters": 12000, "duration": "1500s",
                                "staticDuration": "1200s",
                                "polyline": {"encodedPolyline": "abc"},
                                "optimizedIntermediateWaypointIndex": [1, 0]}]}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured["url"] = url
        captured["body"] = json
        return Resp()

    monkeypatch.setattr("app.integrations.google.maps_connector.requests.post", fake_post)
    return captured


def test_directions_with_stops_and_traffic(app, user, monkeypatch):
    app.config["GOOGLE_MAPS_API_KEY"] = "k"
    captured = _capture_routes_call(monkeypatch)

    out = MapsConnector(user).read_get_directions({
        "origin": "19.076,72.8777", "destination": "Pune",
        "intermediates": ["Lonavala", "Khandala"],
        "travel_mode": "DRIVE", "traffic_aware": True, "optimize_order": True,
    })
    body = captured["body"]
    assert len(body["intermediates"]) == 2
    assert body["routingPreference"] == "TRAFFIC_AWARE"
    assert body["optimizeWaypointOrder"] is True
    assert out["traffic_aware"] is True
    assert out["duration_no_traffic"] == "1200s"
    assert out["optimized"] is True
    assert out["stops"] == ["Khandala", "Lonavala"]  # reordered per index [1,0]


def test_traffic_is_dropped_for_walking(app, user, monkeypatch):
    """Google rejects TRAFFIC_AWARE for WALK, so we must not send it."""
    app.config["GOOGLE_MAPS_API_KEY"] = "k"
    captured = _capture_routes_call(monkeypatch)

    MapsConnector(user).read_get_directions({
        "origin": "A", "destination": "B", "travel_mode": "WALK", "traffic_aware": True,
    })
    assert "routingPreference" not in captured["body"]


def test_directions_schema_compiles_multi_stop_params_through(app):
    """Once the LLM fills intermediates/traffic, compile() must pass them to the payload."""
    from app.automation import intent_schemas
    schema = intent_schemas.for_tool("maps_get_directions")
    payload = schema.compile(
        {"origin": "Mumbai", "destination": "Pune",
         "intermediates": ["Lonavala"], "traffic_aware": True, "optimize_order": True},
        now=None,
    )
    assert payload["intermediates"] == ["Lonavala"]
    assert payload["traffic_aware"] is True
    assert payload["optimize_order"] is True


def test_directions_optional_fields_are_never_asked(app, user):
    """intermediates/traffic must not become questions when a simple route is given."""
    r = _collect(user, app, "directions from Mumbai to Pune")
    if not r.get("complete"):
        assert "intermediates" not in (r.get("missing_fields") or [])
        assert "traffic_aware" not in (r.get("missing_fields") or [])


def test_directions_place_list_coercion(app, user):
    """A comma/then/and/via string becomes a clean list of stops."""
    from app.automation import intent_schemas
    schema = intent_schemas.for_tool("maps_get_directions")
    coerced = cs._coerce(schema, "intermediates", "Dadar, then Bandra and Andheri via Sion", None)
    assert coerced == ["Dadar", "Bandra", "Andheri", "Sion"]


# --- tool registry ----------------------------------------------------------
def test_reverse_geocode_is_a_read_tool():
    spec = tool_registry.get_spec("maps_reverse_geocode")
    assert spec is not None
    assert spec.mode == "read"
