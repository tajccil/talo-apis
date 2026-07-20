"""Daily Brief — events-only MVP (US-E3-API-1).

The brief is a thin wrapper over the calendar aggregator, so these tests mock
``get_unified_events`` and focus on the brief's own contract: auth, today-only
filtering, sort order, graceful-empty, and the stable null-placeholder envelope
that native builds against before weather/travel/greeting land.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.brief import brief_service


def _event(title, start_iso, provider="google", **extra):
    return {
        "id": extra.get("id", title.lower().replace(" ", "-")),
        "title": title,
        "start_time": start_iso,
        "end_time": extra.get("end_time"),
        "location": extra.get("location"),
        "provider": provider,
    }


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


@pytest.fixture(autouse=True)
def _utc_tz(app):
    """Pin the brief's timezone to UTC so 'today' math is deterministic.

    The real app uses DEFAULT_TIMEZONE (Asia/Kolkata in this repo); that's
    correct product behaviour but makes UTC-relative fixtures ambiguous, so the
    tests fix it to UTC and build their events in UTC.
    """
    app.config["DEFAULT_TIMEZONE"] = "UTC"


@pytest.fixture()
def today_utc():
    return datetime.now(timezone.utc)


# --- acceptance criteria (named in the ticket) ------------------------------
def test_daily_brief_requires_auth(client):
    r = client.get("/api/brief/daily")
    assert r.status_code == 401
    assert r.get_json()["error"] == "unauthorized"


def test_daily_brief_returns_today_events_only(client, make_user, auth_headers, monkeypatch, today_utc):
    events = [
        _event("Standup", _iso(today_utc.replace(hour=9, minute=0))),
        _event("Tomorrow sync", _iso((today_utc + timedelta(days=1)).replace(hour=9))),
    ]
    monkeypatch.setattr(brief_service.calendar_aggregator, "get_unified_events",
                        lambda user, start, end: events)

    r = client.get("/api/brief/daily", headers=auth_headers(make_user()))
    assert r.status_code == 200
    titles = [e["title"] for e in r.get_json()["events"]]
    assert titles == ["Standup"]  # tomorrow's event filtered out


def test_daily_brief_empty_when_no_calendar_connected(client, make_user, auth_headers, monkeypatch):
    monkeypatch.setattr(brief_service.calendar_aggregator, "get_unified_events",
                        lambda user, start, end: [])
    r = client.get("/api/brief/daily", headers=auth_headers(make_user()))
    assert r.status_code == 200
    assert r.get_json()["events"] == []  # 200 + empty, never an error


def test_daily_brief_events_sorted_by_start_time(client, make_user, auth_headers, monkeypatch, today_utc):
    events = [
        _event("Noon", _iso(today_utc.replace(hour=12, minute=0))),
        _event("Nine", _iso(today_utc.replace(hour=9, minute=0))),
        _event("Three", _iso(today_utc.replace(hour=15, minute=0))),
    ]
    monkeypatch.setattr(brief_service.calendar_aggregator, "get_unified_events",
                        lambda user, start, end: events)
    r = client.get("/api/brief/daily", headers=auth_headers(make_user()))
    starts = [e["start_time"] for e in r.get_json()["events"]]
    assert starts == sorted(starts)


def test_daily_brief_response_envelope_has_null_placeholders(client, make_user, auth_headers, monkeypatch):
    monkeypatch.setattr(brief_service.calendar_aggregator, "get_unified_events",
                        lambda user, start, end: [])
    r = client.get("/api/brief/daily", headers=auth_headers(make_user()))
    body = r.get_json()
    # The stable envelope native builds against. "knowledge" is an additive
    # nullable placeholder (populated only when the knowledge base is enabled);
    # "termReminders" is an additive list field (US-E8-API-2), [] not null.
    assert set(body) == {
        "date", "events", "weather", "travel", "greeting", "suggestions",
        "termReminders", "knowledge",
    }
    # With no live location and no calendar, weather/travel can't be computed and
    # stay null — but the greeting is always present for today's brief.
    assert body["weather"] is None
    assert body["travel"] is None
    assert isinstance(body["greeting"], str) and body["greeting"]
    assert body["suggestions"] == []
    # termReminders is a checked-but-empty list (no children/terms), never null.
    assert body["termReminders"] == []


# --- term reminders (US-E8-API-2) -------------------------------------------
def _seed_term(user, name, start, end, label="Autumn Term"):
    from app.models.family_member import FamilyMember, TermDate
    m = FamilyMember(user_id=str(user.id), name=name)
    m.term_dates = [TermDate(label=label, start_date=start, end_date=end)]
    return m.save()


def test_daily_brief_includes_term_reminders_when_upcoming(
    client, make_user, auth_headers, monkeypatch, today_utc,
):
    monkeypatch.setattr(brief_service.calendar_aggregator, "get_unified_events",
                        lambda user, start, end: [])
    user = make_user()
    member = _seed_term(user, "Jamie", today_utc + timedelta(days=5), today_utc + timedelta(days=40))
    r = client.get("/api/brief/daily", headers=auth_headers(user))
    body = r.get_json()
    assert len(body["termReminders"]) == 1
    entry = body["termReminders"][0]
    assert entry["family_member_id"] == str(member.id)
    assert entry["child_name"] == "Jamie"
    assert entry["label"] == "Autumn Term"
    assert entry["days_until"] == 5


def test_daily_brief_term_reminders_empty_when_no_upcoming_dates(
    client, make_user, auth_headers, monkeypatch, today_utc,
):
    monkeypatch.setattr(brief_service.calendar_aggregator, "get_unified_events",
                        lambda user, start, end: [])
    user = make_user()
    # A term far outside the 14-day window contributes nothing.
    _seed_term(user, "Jamie", today_utc + timedelta(days=60), today_utc + timedelta(days=90))
    r = client.get("/api/brief/daily", headers=auth_headers(user))
    assert r.get_json()["termReminders"] == []


# --- edge cases -------------------------------------------------------------
def test_daily_brief_accepts_explicit_date(client, make_user, auth_headers, monkeypatch):
    events = [
        _event("On the day", "2026-07-11T09:00:00Z"),
        _event("Day before", "2026-07-10T09:00:00Z"),
    ]
    monkeypatch.setattr(brief_service.calendar_aggregator, "get_unified_events",
                        lambda user, start, end: events)
    r = client.get("/api/brief/daily?date=2026-07-11", headers=auth_headers(make_user()))
    body = r.get_json()
    assert body["date"] == "2026-07-11"
    assert [e["title"] for e in body["events"]] == ["On the day"]


@pytest.mark.parametrize("bad", ["not-a-date", "2026-13-40", "11-07-2026", "2026/07/11", "today"])
def test_daily_brief_rejects_a_malformed_date(client, make_user, auth_headers, bad):
    r = client.get(f"/api/brief/daily?date={bad}", headers=auth_headers(make_user()))
    assert r.status_code == 400
    assert r.get_json()["error"] == "bad_request"


def test_daily_brief_all_day_event_counts_for_that_date(client, make_user, auth_headers, monkeypatch):
    """All-day events carry a bare date, not a timestamp -- they must still match."""
    monkeypatch.setattr(brief_service.calendar_aggregator, "get_unified_events",
                        lambda user, start, end: [_event("Holiday", "2026-07-11")])
    r = client.get("/api/brief/daily?date=2026-07-11", headers=auth_headers(make_user()))
    assert [e["title"] for e in r.get_json()["events"]] == ["Holiday"]


def test_daily_brief_skips_events_with_unparseable_start(client, make_user, auth_headers, monkeypatch):
    monkeypatch.setattr(brief_service.calendar_aggregator, "get_unified_events",
                        lambda user, start, end: [_event("Broken", "not-a-timestamp"),
                                                  _event("Good", "2026-07-11T09:00:00Z")])
    r = client.get("/api/brief/daily?date=2026-07-11", headers=auth_headers(make_user()))
    assert [e["title"] for e in r.get_json()["events"]] == ["Good"]


def test_daily_brief_passes_a_day_window_to_the_aggregator(client, make_user, auth_headers, monkeypatch):
    """The fetch should be scoped to one day, not the aggregator's default 7."""
    seen = {}

    def capture(user, start, end):
        seen["start"], seen["end"] = start, end
        return []

    monkeypatch.setattr(brief_service.calendar_aggregator, "get_unified_events", capture)
    client.get("/api/brief/daily?date=2026-07-11", headers=auth_headers(make_user()))
    assert seen["start"].startswith("2026-07-11")
    assert seen["end"].startswith("2026-07-12")  # exclusive next-day midnight


# --- service is usable without a Flask request context ----------------------
def test_service_is_pure_and_context_free(app, make_user, monkeypatch):
    monkeypatch.setattr(brief_service.calendar_aggregator, "get_unified_events",
                        lambda user, start, end: [])
    out = brief_service.get_daily_brief(make_user(), date="2026-07-11", tz_name="UTC")
    assert out["date"] == "2026-07-11"
    assert out["events"] == []


# --- Phase 3: enrichment (weather + travel + greeting) ----------------------
def test_brief_enriches_today_with_weather_and_travel(app, make_user, auth_headers, client, monkeypatch):
    """When it's today and the user has a live location + an event with a venue,
    the brief fills weather, travel (leave-by) and suggestions."""
    from datetime import datetime, timezone
    from app.services import location_service
    from app.integrations.google.weather_connector import WeatherConnector
    from app.travel import travel_planner

    app.config["DEFAULT_TIMEZONE"] = "UTC"
    user = make_user()

    # A stored live location (origin for the plan). Skip reverse-geocode HTTP.
    monkeypatch.setattr("app.integrations.google.maps_connector.MapsConnector.execute_read_action",
                        lambda self, a, p: {"status": "ok"})
    location_service.save_location(user, {"lat": 19.0, "lng": 72.8})

    # An event later TODAY with a location. Clamp to end-of-day (UTC) so the event
    # never rolls into TOMORROW when the suite runs within 3h of UTC midnight —
    # otherwise the brief (correctly) filters it out of "today's events" and the
    # travel card is empty, making this test flaky by wall-clock time.
    now = datetime.now(timezone.utc)
    later = min(
        now.replace(microsecond=0) + timedelta(hours=3),
        now.replace(hour=23, minute=59, second=0, microsecond=0),
    )
    monkeypatch.setattr(brief_service.calendar_aggregator, "get_unified_events",
                        lambda u, start, end: [_event("Board meeting", _iso(later), location="HQ Tower")])

    # Mock weather + the composed plan so no real HTTP happens.
    monkeypatch.setattr(WeatherConnector, "execute_read_action",
                        lambda self, a, p: {"condition": "Light rain",
                                            "precipitation_chance_percent": 65, "summary": "Rainy."})
    monkeypatch.setattr(travel_planner, "plan_travel",
                        lambda u, params, now=None, tzinfo=None: {
                            "destination": "HQ Tower", "leave_by": later.isoformat(),
                            "summary": "Leave by 2:10 PM to arrive comfortably.",
                            "suggestions": ["Traffic is heavier than usual on this route right now."]})

    r = client.get("/api/brief/daily", headers=auth_headers(user))
    body = r.get_json()
    assert body["greeting"] and isinstance(body["greeting"], str)
    assert body["weather"]["condition"] == "Light rain"
    assert body["travel"]["destination"] == "HQ Tower"
    assert any("Leave by 2:10 PM" in s for s in body["suggestions"])
    assert any("Traffic" in s for s in body["suggestions"])


def test_daily_brief_greeting_includes_name_and_event_count(app, make_user, auth_headers, client, monkeypatch):
    """US-E3-API-3: today's greeting carries the user's name and the real count."""
    user = make_user()  # display_name == "Test User"
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(brief_service.calendar_aggregator, "get_unified_events",
                        lambda u, start, end: [_event("Standup", _iso(now))])
    body = client.get("/api/brief/daily", headers=auth_headers(user)).get_json()
    assert "Test User" in body["greeting"]
    assert "1 event today" in body["greeting"]


def test_daily_brief_greeting_free_day_when_no_events(app, make_user, auth_headers, client, monkeypatch):
    user = make_user()
    monkeypatch.setattr(brief_service.calendar_aggregator, "get_unified_events",
                        lambda u, start, end: [])
    body = client.get("/api/brief/daily", headers=auth_headers(user)).get_json()
    assert "free day" in body["greeting"]
    assert "0 events" not in body["greeting"]
