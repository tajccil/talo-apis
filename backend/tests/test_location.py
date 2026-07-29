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


# --- weather location extraction / context / repair (E0 chat quality) -------
@pytest.mark.parametrize("message", [
    "How is the weather today",
    "How is the weather today?",
    "Can you tell me the weather",
    "Weather today",
    "what's the weather",
])
def test_weather_never_parses_sentence_fragment_as_city(app, user, message):
    """Regression: "How is the" / "Can you tell me the" must never reach geocode."""
    r = _collect(user, app, message, user_location=MUMBAI)
    assert r["tool"] == "weather_current"
    loc = (r.get("collected") or {}).get("location") or ""
    assert "how is" not in loc.lower()
    assert "tell me" not in loc.lower()
    assert "can you" not in loc.lower()
    # With device location available → CURRENT_LOCATION (coords), not ask/junk.
    assert r["complete"] is True
    assert loc == "19.076,72.8777"


def test_weather_in_sweden_uses_sweden(app, user):
    r = _collect(user, app, "Weather in Sweden", user_location=MUMBAI)
    assert r["tool"] == "weather_current"
    assert "Sweden" in (r["collected"].get("location") or "")
    assert r["complete"] is True


def test_weather_followup_reuses_sweden(app, user):
    first = _collect(user, app, "Weather in Sweden")
    assert "Sweden" in (first["collected"].get("location") or "")
    state = first["state"]
    # Simulate memory that survives a dropped client state.
    ctx = (state or {}).get("calendar_context") or {}
    assert ctx.get("active_weather_location")
    second = cs.collect(
        user, app.config, "How about tomorrow?", state=state,
    )
    assert second["tool"] == "weather_forecast"
    assert second["collected"].get("scope") == "tomorrow"
    assert "Sweden" in (second["collected"].get("location") or "")


def test_my_location_overrides_previous_sweden(app, user):
    first = _collect(user, app, "Weather in Sweden")
    second = cs.collect(
        user, app.config, "What's the weather in my location?",
        state=first["state"], user_location=MUMBAI,
    )
    assert second["tool"] == "weather_current"
    loc = second["collected"].get("location") or ""
    assert "Sweden" not in loc
    assert loc == "19.076,72.8777"


def test_location_repair_retries_auto_lookup(app, user):
    """After needs_location, 'I already enabled location' retries CURRENT_LOCATION."""
    # Force a here-token weather ask with no coords → needs_location + repair stash.
    first = _collect(user, app, "what is the weather near me")
    assert first.get("reply") == "needs_location"
    ctx = ((first.get("state") or {}).get("calendar_context") or {})
    assert ctx.get("pending_location_repair")

    second = cs.collect(
        user, app.config, "I already enabled location.",
        state=first["state"], user_location=MUMBAI,
    )
    assert second.get("reply") != "needs_location"
    assert second["tool"] == "weather_current"
    assert second["collected"].get("location") == "19.076,72.8777"
    assert second["complete"] is True


def test_cant_you_detect_location_explains_without_city_loop(app, user):
    r = _collect(user, app, "Can't you detect my location?")
    assert r.get("reply") == "location_capability"
    assert r.get("matched") is False
    msg = (r.get("message") or "").lower()
    assert "location" in msg
    # Must not invent a city ask-loop or route to reverse-geocode as a place search.
    assert r.get("tool") != "maps_reverse_geocode"
    assert "which city" not in msg
    assert "which place" not in msg


def test_clean_place_rejects_sentence_fragments():
    assert loc.clean_place_text("How is the") is None
    assert loc.clean_place_text("Can you tell me the") is None
    assert loc.clean_place_text("What is the") is None
    assert loc.clean_place_text("Sweden") == "Sweden"
    assert loc.is_weather_followup("How about tomorrow?")
    assert loc.is_location_repair("I already enabled location.")
    assert loc.is_location_detect_question("Can't you detect my location?")
    assert loc.message_wants_current_location("What's the weather in my location?")
    assert loc.message_wants_current_location("Use my current location")
    assert loc.is_location_affirmation("Exactly")
    assert loc.is_location_affirmation("That's my location")
    assert loc.is_location_affirmation("J.P. Nagar IS my location")
    assert loc.is_bare_weather_demand("Just tell me the weather")


# --- weather clarification policy (P1: no GPS → "Which area?" loop) ---------
JP_NAGAR = {"lat": 12.9039388, "lng": 77.6011482}


def test_weather_today_with_gps_no_clarification(app, user):
    r = _collect(user, app, "What's the weather like today?", user_location=JP_NAGAR)
    assert r["tool"] == "weather_current"
    assert r["complete"] is True
    assert r["collected"]["location"] == "12.9039388,77.6011482"
    assert not r.get("questions")
    ctx = ((r.get("state") or {}).get("calendar_context") or {})
    assert ctx.get("weather_clarification_resolved") is True


def test_weather_here_uses_gps_no_clarification(app, user):
    r = _collect(user, app, "What's the weather here?", user_location=JP_NAGAR)
    assert r["tool"] == "weather_current"
    assert r["complete"] is True
    assert r["collected"]["location"] == "12.9039388,77.6011482"


def test_use_my_current_location_after_weather_stays_on_weather(app, user):
    first = _collect(user, app, "What's the weather like today?", user_location=JP_NAGAR)
    assert first["complete"] is True
    second = cs.collect(
        user, app.config, "Use my current location",
        state=first["state"], user_location=JP_NAGAR,
    )
    assert second["tool"] == "weather_current"
    assert second.get("tool") != "maps_reverse_geocode"
    assert second["complete"] is True
    assert second["collected"]["location"] == "12.9039388,77.6011482"


@pytest.mark.parametrize("reply", [
    "That's my location",
    "Exactly",
    "J.P. Nagar IS my location",
])
def test_location_affirmation_after_weather_continues(app, user, reply):
    first = _collect(user, app, "What's the weather like today?", user_location=JP_NAGAR)
    second = cs.collect(
        user, app.config, reply, state=first["state"], user_location=JP_NAGAR,
    )
    assert second["tool"] == "weather_current"
    assert second.get("tool") != "maps_reverse_geocode"
    assert second["complete"] is True
    # Must not regress to asking for a city / area again.
    assert not second.get("questions")
    assert second["collected"].get("location")


def test_just_tell_me_the_weather_returns_weather(app, user):
    first = _collect(user, app, "What's the weather like today?", user_location=JP_NAGAR)
    second = cs.collect(
        user, app.config, "Just tell me the weather",
        state=first["state"], user_location=JP_NAGAR,
    )
    assert second["tool"] == "weather_current"
    assert second["complete"] is True
    assert second["collected"]["location"] == "12.9039388,77.6011482"


# --- weather temporal follow-ups (P1: later today → hourly, not 5-day) -------
def _weather_then(app, user, followup: str, first="What's the weather like today?"):
    first_r = _collect(user, app, first, user_location=JP_NAGAR)
    assert first_r["complete"] is True
    return cs.collect(
        user, app.config, followup, state=first_r["state"], user_location=JP_NAGAR,
    )


def test_weather_later_today_routes_hourly_not_5day(app, user):
    r = _weather_then(app, user, "Will it rain later today?")
    assert r["tool"] == "weather_hourly"
    assert r["tool"] != "weather_forecast"
    assert r["collected"].get("location") == "12.9039388,77.6011482"
    assert int(r["collected"].get("hours") or 0) >= 6
    assert r["collected"].get("focus") == "rain"
    ctx = ((r.get("state") or {}).get("calendar_context") or {})
    assert ctx.get("weather_forecast_granularity") == "hourly"
    assert ctx.get("active_weather_location")


def test_weather_tonight_routes_hourly(app, user):
    r = _weather_then(app, user, "Tonight?")
    assert r["tool"] == "weather_hourly"
    assert r["collected"].get("location") == "12.9039388,77.6011482"


def test_weather_tomorrow_same_location(app, user):
    r = _weather_then(app, user, "Tomorrow?")
    assert r["tool"] == "weather_forecast"
    assert r["collected"].get("scope") == "tomorrow"
    assert r["collected"].get("location") == "12.9039388,77.6011482"


def test_weather_weekend_daily(app, user):
    r = _weather_then(app, user, "Weekend?")
    assert r["tool"] == "weather_forecast"
    assert r["collected"].get("scope") == "weekend"
    assert r["collected"].get("location") == "12.9039388,77.6011482"


def test_weather_umbrella_remaining_today(app, user):
    r = _weather_then(app, user, "Should I carry an umbrella?")
    assert r["tool"] == "weather_hourly"
    assert r["collected"].get("focus") == "rain"
    assert r["collected"].get("location") == "12.9039388,77.6011482"


def test_weather_stop_raining_near_term(app, user):
    r = _weather_then(app, user, "Will it stop raining?")
    assert r["tool"] == "weather_hourly"
    assert r["collected"].get("focus") == "rain"
    assert int(r["collected"].get("hours") or 0) <= 12


def test_weather_at_6pm_hourly(app, user):
    r = _weather_then(app, user, "How hot will it be at 6 PM?")
    assert r["tool"] == "weather_hourly"
    assert r["collected"].get("location") == "12.9039388,77.6011482"


def test_weather_and_tomorrow_keeps_location(app, user):
    r = _weather_then(app, user, "And tomorrow?")
    assert r["tool"] == "weather_forecast"
    assert r["collected"].get("scope") == "tomorrow"
    assert r["collected"].get("location") == "12.9039388,77.6011482"


def test_weather_time_scope_helpers():
    assert loc.weather_tool_for("Will it rain later today?") == "weather_hourly"
    assert loc.weather_tool_for("Tonight?") == "weather_hourly"
    assert loc.weather_tool_for("Tomorrow?") == "weather_forecast"
    assert loc.weather_tool_for("Weekend?") == "weather_forecast"
    assert loc.weather_tool_for("next 5 days") == "weather_forecast"
    assert loc.weather_tool_for("right now") == "weather_current"
    assert loc.is_weather_followup("Will it rain later today?")
    assert loc.is_weather_followup("Should I carry an umbrella?")
    assert loc.is_weather_followup("And tomorrow?")


def test_coords_resolve_uses_reverse_geocode_label_only(app, user, monkeypatch):
    """GPS coords hit weather directly; reverse-geocode is display label only."""
    from app.integrations.google.weather_connector import WeatherConnector

    calls = {"geocode": 0, "places": 0}

    class _Resp:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self._payload

    def fake_get(url, **kwargs):
        if "geocode" in url:
            calls["geocode"] += 1
            return _Resp({
                "status": "OK",
                "results": [{
                    "address_components": [
                        {"long_name": "J.P. Nagar", "types": ["sublocality", "sublocality_level_1"]},
                        {"long_name": "Bengaluru", "types": ["locality"]},
                    ],
                    "formatted_address": "J.P. Nagar, Bengaluru, Karnataka, India",
                }],
            })
        raise AssertionError(f"unexpected GET {url}")

    def fake_post(url, **kwargs):
        calls["places"] += 1
        raise AssertionError("coords must not Places-search")

    monkeypatch.setattr(
        "app.integrations.google.weather_connector.requests.get", fake_get,
    )
    monkeypatch.setattr(
        "app.integrations.google.weather_connector.requests.post", fake_post,
    )
    monkeypatch.setattr(
        WeatherConnector, "_api_key", lambda self: "test-key",
    )
    lat, lng, label = WeatherConnector(user)._resolve_location("12.9039388,77.6011482")
    assert (lat, lng) == (12.9039388, 77.6011482)
    assert label == "J.P. Nagar"
    assert calls["geocode"] == 1
    assert calls["places"] == 0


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
