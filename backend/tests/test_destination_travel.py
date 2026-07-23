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


# --- post-write Epic E3 enrichment ----------------------------------------

def test_enrich_after_create_resolves_title_and_warms_brief(app, user, monkeypatch):
    """'Meghana Hotel' create → Places → location write → travel + brief cache."""
    hotel = {
        "place_id": "places/meghana",
        "name": "Meghana Foods",
        "address": "Residency Rd, Bengaluru",
    }
    _mock_places(monkeypatch, [hotel])
    _mock_travel_plan(monkeypatch, destination="Meghana Foods, Residency Rd, Bengaluru")
    writes = []

    def capture(u, tool, payload, confirmed=False):
        writes.append((tool, payload))
        return {"status": "ok", "result": {"event_id": payload.get("event_id")}}

    monkeypatch.setattr("app.automation.execution_policy.run", capture)
    cached = []

    def fake_cache_set(uid, kind, key, payload, ttl):
        cached.append((kind, key, payload))

    monkeypatch.setattr("app.models.brief_cache.cache_set", fake_cache_set)
    monkeypatch.setattr(
        "app.services.location_service.coords_str_for", lambda u: "12.97,77.59",
    )

    start = (NOW + timedelta(hours=6)).isoformat()
    out = destination_travel.enrich_after_calendar_write(
        user,
        tool="calendar_create_event",
        payload={"title": "Meghana Hotel", "start": start},
        result={"event_id": "ev-hotel", "id": "ev-hotel"},
        now=NOW,
    )
    assert out and out.get("travel")
    assert out["location_written"] is True
    assert writes and writes[0][1]["location"]
    assert any(c[0] == "travel" for c in cached)


def test_enrich_recalculates_when_start_time_changes(app, user, monkeypatch):
    """Conflict-style reschedule 3pm → 6pm recalculates leave_by via new arrive_by."""
    hotel = {
        "place_id": "places/meghana",
        "name": "Meghana Foods",
        "address": "Bengaluru",
    }
    _mock_places(monkeypatch, [hotel])
    seen = {}

    def fake_plan(user, params, *, now=None, tzinfo=None):
        seen["arrive_by"] = params.get("arrive_by")
        return {
            "destination": hotel["name"],
            "leave_by": params.get("arrive_by"),
            "arrive_by": params.get("arrive_by"),
            "suggestions": ["Traffic is heavier than usual on this route right now."],
            "summary": f"Trip for {params.get('arrive_by')}",
            "distance_km": 8.0,
            "duration_text": "25 min",
        }

    monkeypatch.setattr("app.travel.travel_planner.plan_travel", fake_plan)
    monkeypatch.setattr(
        "app.automation.destination_travel.update_event_location",
        lambda *a, **k: {"status": "ok"},
    )
    monkeypatch.setattr("app.models.brief_cache.cache_set", lambda *a, **k: None)
    monkeypatch.setattr(
        "app.services.location_service.coords_str_for", lambda u: "12.97,77.59",
    )

    new_start = (NOW + timedelta(hours=6)).isoformat()
    out = destination_travel.enrich_after_calendar_write(
        user,
        tool="calendar_update_event",
        payload={
            "event_id": "ev-hotel",
            "title": "Meghana Hotel",
            "start": new_start,
            "location": None,
        },
        result={"event_id": "ev-hotel"},
        now=NOW,
    )
    assert out and out["travel"]
    assert seen["arrive_by"] == new_start


def test_enrich_skips_non_place_titles(app, user, monkeypatch):
    _mock_places(monkeypatch, [])
    out = destination_travel.enrich_after_calendar_write(
        user,
        tool="calendar_create_event",
        payload={"title": "Daily Standup", "start": (NOW + timedelta(hours=1)).isoformat()},
        result={"event_id": "ev-standup"},
        now=NOW,
    )
    assert out is None


def test_enrich_asks_when_places_ambiguous(app, user, monkeypatch):
    """Multiple Places matches → ask the user instead of skipping enrichment."""
    _mock_places(monkeypatch, [
        {"place_id": "a", "name": "Meghana Foods Indiranagar", "address": "Indiranagar"},
        {"place_id": "b", "name": "Meghana Foods Residency Road", "address": "Residency Rd"},
    ])
    out = destination_travel.enrich_after_calendar_write(
        user,
        tool="calendar_create_event",
        payload={"title": "Meghana Hotel", "start": (NOW + timedelta(hours=6)).isoformat()},
        result={"event_id": "ev-ambig"},
        now=NOW,
    )
    assert out and out.get("status") == "needs_place_selection"
    assert out.get("reply") == destination_travel.STAGE_PLACE_SELECTION
    assert len(out.get("places") or []) == 2
    assert (out.get("pending") or {}).get("after_write") is True
    assert (out.get("pending") or {}).get("event", {}).get("event_id") == "ev-ambig"


def test_enrich_persists_event_travel(app, user, monkeypatch):
    hotel = {
        "place_id": "places/meghana",
        "name": "Meghana Foods",
        "address": "Bengaluru",
    }
    _mock_places(monkeypatch, [hotel])
    _mock_travel_plan(monkeypatch, destination="Meghana Foods, Bengaluru")
    monkeypatch.setattr(
        "app.automation.destination_travel.update_event_location",
        lambda *a, **k: {"status": "ok"},
    )
    monkeypatch.setattr("app.models.brief_cache.cache_set", lambda *a, **k: None)
    monkeypatch.setattr(
        "app.services.location_service.coords_str_for", lambda u: "12.97,77.59",
    )
    start = (NOW + timedelta(hours=6)).isoformat()
    out = destination_travel.enrich_after_calendar_write(
        user,
        tool="calendar_create_event",
        payload={"title": "Meghana Hotel", "start": start},
        result={"event_id": "ev-persist"},
        now=NOW,
    )
    assert out and out.get("travel")
    from app.models.event_travel import get_event_travel
    stored = get_event_travel(user, "ev-persist")
    assert stored and stored.get("destination")


def test_execute_write_now_attaches_travel_on_create(app, user, monkeypatch):
    """_execute_write_now surfaces travel on the collect response after create."""
    from app.automation import intent_schemas

    hotel = {
        "place_id": "places/meghana",
        "name": "Meghana Foods",
        "address": "Bengaluru",
    }
    _mock_places(monkeypatch, [hotel])
    _mock_travel_plan(monkeypatch)

    def fake_run(u, tool, payload, confirmed=False):
        return {
            "mode": "write",
            "executed": True,
            "result": {
                "event_id": "ev1",
                "id": "ev1",
                "status": "created",
                "title": payload.get("title"),
            },
        }

    monkeypatch.setattr("app.automation.execution_policy.run", fake_run)
    monkeypatch.setattr("app.models.brief_cache.cache_set", lambda *a, **k: None)
    monkeypatch.setattr(
        "app.services.location_service.coords_str_for", lambda u: "12.97,77.59",
    )

    schema = intent_schemas.resolve("calendar_create_event")
    start = (NOW + timedelta(hours=6)).isoformat()
    payload = {
        "title": "Meghana Hotel",
        "start": start,
        "end": (NOW + timedelta(hours=7)).isoformat(),
    }
    out = collect_service._execute_write_now(
        user, schema, payload, {"title": "Meghana Hotel"}, {},
    )
    assert out.get("executed") is True
    assert out.get("travel")
    assert out.get("suggestions")


# --- appointment title → travel gating --------------------------------------

def test_classify_appointment_with_person_is_ambiguous():
    d = destination_travel.classify_event_destination({
        "title": "Appointment with Sneh A",
    })
    assert d["kind"] == "ambiguous"
    assert "Sneh" in (d.get("label") or "")
    assert destination_travel._destination_query_for_event({
        "title": "Appointment with Sneh A",
    }) is None


def test_classify_appointment_at_clinic_is_explicit_place():
    d = destination_travel.classify_event_destination({
        "title": "Appointment at Apollo Clinic",
    })
    assert d["kind"] == "explicit_place"
    assert "Apollo" in d["query"]


def test_classify_appointment_with_clinic_business_is_place_like():
    d = destination_travel.classify_event_destination({
        "title": "Appointment with Apollo Clinic",
    })
    assert d["kind"] == "place_like"
    assert "Apollo" in d["query"]


def test_classify_explicit_location_field_is_confirmed():
    d = destination_travel.classify_event_destination({
        "title": "Appointment with Sneh A",
        "location": "12 MG Road, Bengaluru",
    })
    assert d["kind"] == "confirmed_location"
    assert d["query"] == "12 MG Road, Bengaluru"


def test_enrich_asks_before_geocoding_person_appointment(app, user, monkeypatch):
    """Never geocode 'Sneh A' into a resort — ask person/clinic/location first."""
    called = {"n": 0}

    def boom(self, action, params):
        called["n"] += 1
        raise AssertionError("Places must not run on ambiguous person titles")

    monkeypatch.setattr(MapsConnector, "execute_read_action", boom)
    out = destination_travel.enrich_after_calendar_write(
        user,
        tool="calendar_create_event",
        payload={
            "title": "Appointment with Sneh A",
            "start": (NOW + timedelta(hours=3)).isoformat(),
        },
        result={"event_id": "ev-sneh"},
        now=NOW,
    )
    assert called["n"] == 0
    assert out and out.get("status") == "needs_title_clarification"
    assert out.get("reply") == destination_travel.STAGE_TITLE_MEANING
    assert "person" in (out.get("message") or "").lower()
    assert (out.get("pending") or {}).get("label")


def test_enrich_clinic_title_plans_travel(app, user, monkeypatch):
    clinic = {
        "place_id": "places/apollo",
        "name": "Apollo Clinic",
        "address": "Indiranagar, Bengaluru",
    }
    _mock_places(monkeypatch, [clinic])
    _mock_travel_plan(monkeypatch, destination="Apollo Clinic, Indiranagar, Bengaluru")
    monkeypatch.setattr(
        "app.automation.destination_travel.update_event_location",
        lambda *a, **k: {"status": "ok"},
    )
    monkeypatch.setattr("app.models.brief_cache.cache_set", lambda *a, **k: None)
    out = destination_travel.enrich_after_calendar_write(
        user,
        tool="calendar_create_event",
        payload={
            "title": "Appointment at Apollo Clinic",
            "start": (NOW + timedelta(hours=4)).isoformat(),
        },
        result={"event_id": "ev-clinic"},
        now=NOW,
    )
    assert out and out.get("travel")
    assert out.get("location_written") is True


def test_enrich_with_location_field_plans_travel(app, user, monkeypatch):
    place = {
        "place_id": "places/mg",
        "name": "MG Road",
        "address": "Bengaluru",
    }
    _mock_places(monkeypatch, [place])
    _mock_travel_plan(monkeypatch, destination="MG Road, Bengaluru")
    monkeypatch.setattr(
        "app.automation.destination_travel.update_event_location",
        lambda *a, **k: {"status": "ok"},
    )
    monkeypatch.setattr("app.models.brief_cache.cache_set", lambda *a, **k: None)
    out = destination_travel.enrich_after_calendar_write(
        user,
        tool="calendar_create_event",
        payload={
            "title": "Appointment with Sneh A",
            "location": "MG Road",
            "start": (NOW + timedelta(hours=4)).isoformat(),
        },
        result={"event_id": "ev-loc"},
        now=NOW,
    )
    assert out and out.get("travel")


def test_title_meaning_person_skips_travel(app, user):
    pending = destination_travel.build_title_meaning_clarification(
        {
            "event_id": "ev1",
            "title": "Appointment with Sneha",
            "start_time": (NOW + timedelta(hours=2)).isoformat(),
        },
        "Sneha",
    )["pending"]
    out = destination_travel.continue_after_title_meaning(user, pending, "person")
    assert out.get("status") == "skipped_travel"
    assert "won't plan travel" in (out.get("message") or "").lower()


def test_title_meaning_clinic_searches_places(app, user, monkeypatch):
    clinic = {
        "place_id": "places/sneha",
        "name": "Sneha Clinic",
        "address": "Bengaluru",
    }
    _mock_places(monkeypatch, [clinic])
    _mock_travel_plan(monkeypatch, destination="Sneha Clinic, Bengaluru")
    monkeypatch.setattr(
        "app.automation.destination_travel.update_event_location",
        lambda *a, **k: {"status": "ok"},
    )
    monkeypatch.setattr("app.models.brief_cache.cache_set", lambda *a, **k: None)
    pending = destination_travel.build_title_meaning_clarification(
        {
            "event_id": "ev1",
            "title": "Appointment with Sneha",
            "start_time": (NOW + timedelta(hours=2)).isoformat(),
            "calendar_id": "primary",
            "provider": "google",
        },
        "Sneha",
    )["pending"]
    out = destination_travel.continue_after_title_meaning(user, pending, "place")
    assert out.get("reply") == "travel_plan"
    assert out.get("result") or out.get("travel")


def test_interpretation_correction_detected():
    for msg in (
        "No, not this.",
        "That's not what I meant",
        "You misunderstood",
        "I meant a meeting with my friend",
    ):
        assert destination_travel.is_interpretation_correction(msg), msg
    assert not destination_travel.is_interpretation_correction("Yes")
    assert not destination_travel.is_interpretation_correction("2")


def test_correction_clears_pending_destination(app, user, monkeypatch):
    """After a wrong place interpretation, correction aborts travel and re-asks."""
    state = {
        "calendar_context": {
            destination_travel.PENDING_KEY: {
                "stage": destination_travel.STAGE_PLACE_CONFIRM,
                "after_write": True,
                "query": "Sneh A",
                "candidates": [{"name": "Sneh Resort", "place_id": "x"}],
                "event": {"event_id": "ev1", "title": "Appointment with Sneh A"},
            },
        },
    }
    out = collect_service.collect(
        user, app.config, "No, not this.", state, now=NOW,
    )
    assert out.get("reply") == "interpretation_corrected"
    ctx = (out.get("state") or {}).get("calendar_context") or {}
    assert destination_travel.PENDING_KEY not in ctx


def test_interpret_title_meaning_replies():
    assert destination_travel.interpret_title_meaning_reply("1") == "person"
    assert destination_travel.interpret_title_meaning_reply("a person") == "person"
    assert destination_travel.interpret_title_meaning_reply("2") == "place"
    assert destination_travel.interpret_title_meaning_reply("a clinic") == "place"
    assert destination_travel.interpret_title_meaning_reply("3") == "place"
    assert destination_travel.interpret_title_meaning_reply("a location") == "place"
