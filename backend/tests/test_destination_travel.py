"""Destination-aware travel chat: Places confirm → optional calendar attach → plan."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.automation import collect_service, destination_travel, intent_router
from app.integrations.google.maps_connector import MapsConnector


NOW = datetime(2026, 7, 22, 12, 0, tzinfo=timezone.utc)

AIRPORT = {
    "place_id": "places/airport",
    "name": "Kempegowda International Airport Bengaluru",
    "address": "KIAL Rd, Bengaluru",
}
BUS = {
    "place_id": "places/bus",
    "name": "Kempegowda Bus Station",
    "address": "Majestic, Bengaluru",
}
RAIL = {
    "place_id": "places/rail",
    "name": "Krantivira Sangolli Rayanna (Kempegowda) Railway Station",
    "address": "Bengaluru",
}
CIRCLE = {
    "place_id": "places/circle",
    "name": "Kempegowda Circle",
    "address": "Bengaluru",
}


@pytest.fixture()
def user(make_user):
    return make_user(email="dest-travel@example.com")


def _mock_places(monkeypatch, places):
    def fake(self, action, params):
        assert action == "search_places"
        return {"query": params.get("query"), "places": places, "count": len(places)}

    monkeypatch.setattr(MapsConnector, "execute_read_action", fake)


def _mock_travel_plan(monkeypatch, **overrides):
    base = {
        "origin": "your current location",
        "destination": AIRPORT["name"],
        "distance_km": 35.0,
        "duration_text": "55 min",
        "duration_seconds": 3300,
        "traffic_aware": True,
        "heavy_traffic": True,
        "arrive_by": (NOW + timedelta(hours=8)).isoformat(),
        "leave_by": (NOW + timedelta(hours=6)).isoformat(),
        "weather": {"condition": "Light rain", "summary": "Light rain at destination."},
        "suggestions": [
            "Traffic is heavier than usual on this route right now.",
            "It's an airport — allow extra time for check-in and security.",
            "Rain is likely along the way — leaving a little earlier is a good idea.",
        ],
        "summary": "Here's your trip to Kempegowda International Airport Bengaluru.",
    }
    base.update(overrides)

    def fake(user, params, *, now=None, tzinfo=None):
        return dict(base)

    monkeypatch.setattr("app.travel.travel_planner.plan_travel", fake)
    monkeypatch.setattr(
        "app.services.location_service.coords_str_for", lambda u: "12.97,77.59",
    )


def _mock_events(monkeypatch, events):
    monkeypatch.setattr(
        "app.calendar.calendar_aggregator.get_unified_events",
        lambda u, start=None, end=None: events,
    )


def _event(title="Airport", hours=8, location=None):
    start = NOW + timedelta(hours=hours)
    return {
        "id": f"ev-{title.lower().replace(' ', '-')}",
        "title": title,
        "start_time": start.isoformat(),
        "location": location,
        "provider": "google",
        "calendar_id": "primary",
    }


# --- routing ---------------------------------------------------------------

def test_im_going_to_routes_to_travel_not_calendar(app, user):
    assert intent_router.route("I'm going to Kempegowda Airport")["suggestions"][0]["tool"] == (
        "travel_plan_trip"
    )
    tool = collect_service.detect_tool_for_text(
        app.config, "I'm going to Kempegowda Airport",
    )
    assert tool == "travel_plan_trip"


def test_extract_destination_phrase():
    assert destination_travel.extract_destination_phrase(
        "I'm going to Kempegowda Airport."
    ) == "Kempegowda Airport"
    assert destination_travel.extract_destination_phrase(
        "headed to Infosys Electronics City"
    ) == "Infosys Electronics City"


def test_classify_matches_never_guesses_among_many():
    assert destination_travel.classify_matches("Kempegowda", [AIRPORT, BUS, RAIL, CIRCLE]) == (
        "ambiguous"
    )
    assert destination_travel.classify_matches("Kempegowda Airport", [AIRPORT]) == "high"


# --- chat turns ------------------------------------------------------------

def test_single_place_asks_confirm_not_plans(app, user, monkeypatch):
    _mock_places(monkeypatch, [AIRPORT])
    _mock_events(monkeypatch, [])
    r = collect_service.collect(
        user, app.config, "I'm going to Kempegowda Airport", state={}, now=NOW,
    )
    assert r["reply"] == "place_confirm"
    assert r["matched"] is False
    assert "Kempegowda International Airport" in (r.get("message") or "")
    assert (r.get("state") or {}).get("calendar_context", {}).get("pending_destination")


def test_ambiguous_place_shows_selection(app, user, monkeypatch):
    _mock_places(monkeypatch, [AIRPORT, BUS, RAIL, CIRCLE])
    r = collect_service.collect(
        user, app.config, "I'm going to Kempegowda", state={}, now=NOW,
    )
    assert r["reply"] == "place_selection"
    assert "1." in (r.get("message") or "")
    assert "Bus Station" in (r.get("message") or "")


def test_confirm_then_travel_only_when_no_events(app, user, monkeypatch):
    _mock_places(monkeypatch, [AIRPORT])
    _mock_events(monkeypatch, [])
    _mock_travel_plan(monkeypatch)
    r1 = collect_service.collect(
        user, app.config, "I'm going to Kempegowda Airport", state={}, now=NOW,
    )
    state = r1["state"]
    r2 = collect_service.collect(
        user, app.config, "yes", state=state, now=NOW,
    )
    assert r2["reply"] == "travel_plan"
    assert r2.get("result", {}).get("destination")
    assert r2.get("suggestions")
    assert "pending_destination" not in ((r2.get("state") or {}).get("calendar_context") or {})


def test_confirm_asks_to_attach_location_less_event(app, user, monkeypatch):
    _mock_places(monkeypatch, [AIRPORT])
    _mock_events(monkeypatch, [_event("Airport", hours=8)])
    writes = []

    def capture(user, tool, payload, confirmed=False):
        writes.append((tool, payload, confirmed))
        return {"status": "ok", "result": {"event_id": payload.get("event_id")}}

    monkeypatch.setattr("app.automation.execution_policy.run", capture)
    _mock_travel_plan(monkeypatch)

    r1 = collect_service.collect(
        user, app.config, "I'm going to Kempegowda Airport", state={}, now=NOW,
    )
    assert r1["reply"] == "place_confirm"
    r2 = collect_service.collect(
        user, app.config, "yes", state=r1["state"], now=NOW,
    )
    assert r2["reply"] == "event_location_confirm"
    assert "Airport" in (r2.get("message") or "")
    r3 = collect_service.collect(
        user, app.config, "yes", state=r2["state"], now=NOW,
    )
    assert r3["reply"] == "travel_plan"
    assert writes and writes[0][0] == "calendar_update_event"
    assert writes[0][1]["location"]
    assert writes[0][2] is True


def test_decline_event_attach_still_plans_travel(app, user, monkeypatch):
    _mock_places(monkeypatch, [AIRPORT])
    _mock_events(monkeypatch, [_event("Airport", hours=8)])
    writes = []
    monkeypatch.setattr(
        "app.automation.execution_policy.run",
        lambda *a, **k: writes.append(a) or {"status": "ok", "result": {}},
    )
    _mock_travel_plan(monkeypatch)

    r1 = collect_service.collect(
        user, app.config, "I'm going to Kempegowda Airport", state={}, now=NOW,
    )
    r2 = collect_service.collect(user, app.config, "yes", state=r1["state"], now=NOW)
    r3 = collect_service.collect(
        user, app.config, "No — just plan travel", state=r2["state"], now=NOW,
    )
    assert r3["reply"] == "travel_plan"
    assert not writes


def test_pick_numbered_place_then_travel(app, user, monkeypatch):
    _mock_places(monkeypatch, [AIRPORT, BUS, RAIL, CIRCLE])
    _mock_events(monkeypatch, [])
    _mock_travel_plan(monkeypatch, destination=BUS["name"])

    r1 = collect_service.collect(
        user, app.config, "I'm going to Kempegowda", state={}, now=NOW,
    )
    assert r1["reply"] == "place_selection"
    r2 = collect_service.collect(user, app.config, "2", state=r1["state"], now=NOW)
    assert r2["reply"] == "travel_plan"
    assert "Bus Station" in (r2.get("result") or {}).get("destination", "") or (
        "Bus" in (r2.get("message") or "")
    )


def test_take_me_to_also_confirms_place(app, user, monkeypatch):
    """Existing trip phrasing now goes through Places confirm first."""
    _mock_places(monkeypatch, [{
        "place_id": "places/goi",
        "name": "Gateway of India",
        "address": "Mumbai",
    }])
    _mock_events(monkeypatch, [])
    r = collect_service.collect(
        user, app.config, "take me to Gateway of India", state={}, now=NOW,
    )
    assert r["reply"] == "place_confirm"
    assert r.get("complete") is not True or r.get("matched") is False
