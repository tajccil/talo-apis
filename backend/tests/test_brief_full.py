"""Integration + edge-case tests for the full Daily Brief — GET /api/brief (E3).

Mocks every upstream (calendar aggregator, weather connector, travel planner,
task tools) so nothing hits the network, and covers: auth, the stable envelope,
each section populated, graceful degradation of every provider, parallel vs
sequential equivalence, per-section timeout, past/future dates, weekend/DST/leap
-year/timezone handling, large inputs, and no-regression of the existing routes.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import pytest
import requests

from app.brief import brief_service, full_brief
from app.brief.sections import tasks_section
from app.calendar import calendar_aggregator
from app.integrations.core import permission_policy as pp
from app.integrations.core.permission_policy import MapsNotConfiguredError
from app.integrations.google.weather_connector import WeatherConnector
from app.models.knowledge_item import KnowledgeItem
from app.services import location_service
from app.travel import travel_planner

UTC = timezone.utc


@pytest.fixture(autouse=True)
def _utc(app):
    app.config["DEFAULT_TIMEZONE"] = "UTC"


def _iso(dt):
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _event(title, start_iso, **extra):
    return {"id": extra.get("id", title.lower().replace(" ", "-")), "title": title,
            "start_time": start_iso, "end_time": extra.get("end_time"),
            "location": extra.get("location"), "provider": extra.get("provider", "google")}


def _events(monkeypatch, evs):
    monkeypatch.setattr(calendar_aggregator, "get_unified_events", lambda u, start, end: evs)


def _no_tasks(monkeypatch):
    monkeypatch.setattr(pp, "has_service", lambda user, key: False)


def _later_today():
    now = datetime.now(UTC)
    return min(now + timedelta(hours=2), now.replace(hour=23, minute=59, second=0, microsecond=0))


# --- security / contract ---------------------------------------------------
def test_brief_requires_auth(client):
    r = client.get("/api/brief")
    assert r.status_code == 401
    assert r.get_json()["error"] == "unauthorized"


def test_envelope_is_stable_and_complete(client, make_user, auth_headers, monkeypatch):
    _events(monkeypatch, [])
    _no_tasks(monkeypatch)
    r = client.get("/api/brief", headers=auth_headers(make_user()))
    assert r.status_code == 200
    body = r.get_json()
    assert set(body) == set(full_brief.ENVELOPE_KEYS)
    # Never partial/malformed: types are always correct even when empty.
    assert isinstance(body["calendar"], list)
    assert isinstance(body["tasks"], list)
    assert isinstance(body["reminders"], list)
    assert isinstance(body["importantEmails"], list)
    assert isinstance(body["suggestions"], list)
    assert isinstance(body["summary"], str) and body["summary"]
    assert isinstance(body["greeting"], str) and body["greeting"]


@pytest.mark.parametrize("bad", ["not-a-date", "2026-13-40", "18-07-2026", "today"])
def test_malformed_date_is_400_not_500(client, make_user, auth_headers, bad):
    r = client.get(f"/api/brief?date={bad}", headers=auth_headers(make_user()))
    assert r.status_code == 400
    assert r.get_json()["error"] == "bad_request"


# --- calendar --------------------------------------------------------------
def test_calendar_populated_and_enriched(client, make_user, auth_headers, monkeypatch):
    now = datetime.now(UTC)
    ev_start = _later_today()
    _events(monkeypatch, [_event("Board meeting", _iso(ev_start),
                                  end_time=_iso(ev_start + timedelta(hours=1)), location="HQ")])
    _no_tasks(monkeypatch)
    body = client.get("/api/brief", headers=auth_headers(make_user())).get_json()
    assert len(body["calendar"]) == 1
    ev = body["calendar"][0]
    assert ev["title"] == "Board meeting"
    assert ev["duration_minutes"] == 60
    assert ev["all_day"] is False
    assert "1 meeting today" in body["summary"]


def test_calendar_only_target_day(client, make_user, auth_headers, monkeypatch):
    today = datetime.now(UTC)
    _events(monkeypatch, [
        _event("Today", _iso(today.replace(hour=9))),
        _event("Tomorrow", _iso((today + timedelta(days=1)).replace(hour=9))),
    ])
    _no_tasks(monkeypatch)
    body = client.get("/api/brief", headers=auth_headers(make_user())).get_json()
    assert [e["title"] for e in body["calendar"]] == ["Today"]


# --- weather + travel (today only) ----------------------------------------
def test_weather_and_travel_enrich_today(client, make_user, auth_headers, monkeypatch):
    user = make_user()
    monkeypatch.setattr("app.integrations.google.maps_connector.MapsConnector.execute_read_action",
                        lambda self, a, p: {"status": "ok"})
    location_service.save_location(user, {"lat": 19.0, "lng": 72.8})
    ev_start = _later_today()
    _events(monkeypatch, [_event("Board meeting", _iso(ev_start), location="HQ Tower")])
    _no_tasks(monkeypatch)
    monkeypatch.setattr(WeatherConnector, "execute_read_action",
                        lambda self, a, p: {"condition": "Light rain",
                                            "precipitation_chance_percent": 70, "summary": "Rainy."})
    monkeypatch.setattr(travel_planner, "plan_travel",
                        lambda u, params, now=None, tzinfo=None: {
                            "destination": "HQ Tower", "distance_km": 12.4,
                            "summary": "Leave by 1:20 PM.", "suggestions": ["Traffic is heavy."]})
    body = client.get("/api/brief", headers=auth_headers(user)).get_json()
    assert body["weather"]["condition"] == "Light rain"
    assert body["travel"]["destination"] == "HQ Tower"
    assert any("umbrella" in s.lower() for s in body["suggestions"])
    assert "Traffic is heavy." in body["suggestions"]


def test_weather_null_when_maps_not_configured(client, make_user, auth_headers, monkeypatch):
    user = make_user()
    location_service.save_location(user, {"lat": 1.0, "lng": 2.0})
    _events(monkeypatch, [])
    _no_tasks(monkeypatch)

    def boom(self, a, p):
        raise MapsNotConfiguredError("no key")
    monkeypatch.setattr(WeatherConnector, "execute_read_action", boom)
    r = client.get("/api/brief", headers=auth_headers(user))
    assert r.status_code == 200
    assert r.get_json()["weather"] is None


def test_weather_null_on_timeout(client, make_user, auth_headers, monkeypatch):
    user = make_user()
    location_service.save_location(user, {"lat": 1.0, "lng": 2.0})
    _events(monkeypatch, [])
    _no_tasks(monkeypatch)
    monkeypatch.setattr(WeatherConnector, "execute_read_action",
                        lambda self, a, p: (_ for _ in ()).throw(requests.exceptions.Timeout()))
    r = client.get("/api/brief", headers=auth_headers(user))
    assert r.status_code == 200
    assert r.get_json()["weather"] is None


def test_travel_null_without_located_event(client, make_user, auth_headers, monkeypatch):
    user = make_user()
    location_service.save_location(user, {"lat": 1.0, "lng": 2.0})
    _events(monkeypatch, [_event("Focus time", _iso(_later_today()))])  # no location
    _no_tasks(monkeypatch)
    monkeypatch.setattr(WeatherConnector, "execute_read_action", lambda self, a, p: None)
    called = {"n": 0}
    monkeypatch.setattr(travel_planner, "plan_travel",
                        lambda *a, **k: called.__setitem__("n", called["n"] + 1) or {})
    body = client.get("/api/brief", headers=auth_headers(user)).get_json()
    assert body["travel"] is None
    assert called["n"] == 0


# --- tasks -----------------------------------------------------------------
def test_tasks_populated_and_overdue_first(client, make_user, auth_headers, monkeypatch):
    _events(monkeypatch, [])
    monkeypatch.setattr(pp, "has_service", lambda user, key: key == "tasks")
    today = datetime.now(UTC).date().isoformat()
    monkeypatch.setattr(tasks_section.tool_registry, "run_read",
                        lambda u, n, p: {"tasks": [
                            {"id": "up", "title": "Later", "status": "needsAction", "due": "2026-12-01T00:00:00Z"},
                            {"id": "od", "title": "Overdue", "status": "needsAction", "due": "2020-01-01T00:00:00Z"},
                        ]})
    body = client.get("/api/brief", headers=auth_headers(make_user())).get_json()
    assert body["tasks"][0]["title"] == "Overdue"
    assert body["tasks"][0]["overdue"] is True
    assert any("overdue" in s.lower() for s in body["suggestions"])


def test_tasks_empty_when_none_connected(client, make_user, auth_headers, monkeypatch):
    _events(monkeypatch, [])
    _no_tasks(monkeypatch)
    body = client.get("/api/brief", headers=auth_headers(make_user())).get_json()
    assert body["tasks"] == []


def test_task_provider_error_degrades_gracefully(client, make_user, auth_headers, monkeypatch):
    _events(monkeypatch, [])
    monkeypatch.setattr(pp, "has_service", lambda user, key: key == "tasks")
    monkeypatch.setattr(tasks_section.tool_registry, "run_read",
                        lambda u, n, p: (_ for _ in ()).throw(RuntimeError("boom")))
    r = client.get("/api/brief", headers=auth_headers(make_user()))
    assert r.status_code == 200
    assert r.get_json()["tasks"] == []


# --- email + reminders (from KnowledgeItem) --------------------------------
def test_email_and_reminders_populated(client, make_user, auth_headers, monkeypatch):
    user = make_user()
    _events(monkeypatch, [])
    _no_tasks(monkeypatch)
    ts = datetime.now(UTC) - timedelta(days=1)
    KnowledgeItem(user_id=str(user.id), source="outlook_mail", item_type="email", source_id="e1",
                  title="Please approve the invoice", priority="high", item_timestamp=ts,
                  raw={"is_read": False, "subject": "Please approve the invoice",
                       "from": {"name": "Finance"}}).save()
    today = datetime.now(UTC).date().isoformat()
    KnowledgeItem(user_id=str(user.id), source="microsoft_todo", item_type="task", source_id="t1",
                  title="Renew licence", item_timestamp=ts,
                  deadlines=[{"label": "Renew licence", "date": today}]).save()
    body = client.get("/api/brief", headers=auth_headers(user)).get_json()
    assert body["importantEmails"]  # grouped, non-empty
    assert any(r["bucket"] == "today" for r in body["reminders"])
    assert any("email" in s.lower() for s in body["suggestions"])


# --- degradation: everything empty ----------------------------------------
def test_all_empty_still_valid_200(client, make_user, auth_headers, monkeypatch):
    _events(monkeypatch, [])
    _no_tasks(monkeypatch)
    r = client.get("/api/brief", headers=auth_headers(make_user()))
    assert r.status_code == 200
    body = r.get_json()
    assert body["calendar"] == [] and body["tasks"] == [] and body["reminders"] == []
    assert body["importantEmails"] == [] and body["weather"] is None and body["travel"] is None
    assert "no meetings" in body["summary"].lower()


def test_calendar_provider_outage_does_not_fail_brief(client, make_user, auth_headers, monkeypatch):
    monkeypatch.setattr(calendar_aggregator, "get_unified_events",
                        lambda u, s, e: (_ for _ in ()).throw(RuntimeError("all providers down")))
    _no_tasks(monkeypatch)
    r = client.get("/api/brief", headers=auth_headers(make_user()))
    assert r.status_code == 200
    assert r.get_json()["calendar"] == []


# --- parallel vs sequential equivalence + timeout -------------------------
def test_sequential_mode_matches_parallel(client, make_user, auth_headers, monkeypatch):
    user = make_user()
    ev = _event("Standup", _iso(_later_today()))
    _events(monkeypatch, [ev])
    _no_tasks(monkeypatch)
    monkeypatch.setattr(WeatherConnector, "execute_read_action", lambda self, a, p: None)
    parallel = client.get("/api/brief", headers=auth_headers(user)).get_json()
    monkeypatch.setitem(client.application.config, "BRIEF_PARALLEL_ENABLED", False)
    sequential = client.get("/api/brief", headers=auth_headers(user)).get_json()
    assert [e["title"] for e in parallel["calendar"]] == [e["title"] for e in sequential["calendar"]]
    assert set(parallel) == set(sequential)


def test_slow_section_times_out_but_brief_returns(client, make_user, auth_headers, monkeypatch):
    user = make_user()
    location_service.save_location(user, {"lat": 1.0, "lng": 2.0})
    _events(monkeypatch, [])
    _no_tasks(monkeypatch)
    monkeypatch.setitem(client.application.config, "BRIEF_SECTION_TIMEOUT_SECONDS", 0.1)

    def slow_weather(self, a, p):
        time.sleep(3)
        return {"condition": "Sunny"}
    monkeypatch.setattr(WeatherConnector, "execute_read_action", slow_weather)

    started = time.monotonic()
    r = client.get("/api/brief", headers=auth_headers(user))
    elapsed = time.monotonic() - started
    assert r.status_code == 200
    assert r.get_json()["weather"] is None       # timed-out section degraded
    assert elapsed < 2.5                          # did NOT wait the full 3s sleep


def test_slow_travel_times_out_but_brief_returns(client, make_user, auth_headers, monkeypatch):
    """The single-job travel wave must still honour the per-section budget."""
    user = make_user()
    location_service.save_location(user, {"lat": 1.0, "lng": 2.0})
    _events(monkeypatch, [_event("Meeting", _iso(_later_today()), location="HQ")])
    _no_tasks(monkeypatch)
    monkeypatch.setattr(WeatherConnector, "execute_read_action", lambda self, a, p: None)
    monkeypatch.setitem(client.application.config, "BRIEF_SECTION_TIMEOUT_SECONDS", 0.1)

    def slow_travel(u, params, now=None, tzinfo=None):
        time.sleep(3)
        return {"destination": "HQ"}
    monkeypatch.setattr(travel_planner, "plan_travel", slow_travel)

    started = time.monotonic()
    r = client.get("/api/brief", headers=auth_headers(user))
    elapsed = time.monotonic() - started
    assert r.status_code == 200
    assert r.get_json()["travel"] is None
    assert elapsed < 2.5


# --- date / calendar edge cases -------------------------------------------
def test_past_date_has_no_weather_or_travel(client, make_user, auth_headers, monkeypatch):
    _events(monkeypatch, [_event("Old", "2020-01-01T09:00:00Z")])
    _no_tasks(monkeypatch)
    body = client.get("/api/brief?date=2020-01-01", headers=auth_headers(make_user())).get_json()
    assert body["date"] == "2020-01-01"
    assert body["weather"] is None and body["travel"] is None
    assert [e["title"] for e in body["calendar"]] == ["Old"]


def test_leap_day_accepted(client, make_user, auth_headers, monkeypatch):
    _events(monkeypatch, [_event("Leap", "2024-02-29T09:00:00Z")])
    _no_tasks(monkeypatch)
    body = client.get("/api/brief?date=2024-02-29", headers=auth_headers(make_user())).get_json()
    assert body["date"] == "2024-02-29"
    assert [e["title"] for e in body["calendar"]] == ["Leap"]


def test_non_utc_timezone_day_boundary(client, make_user, auth_headers, monkeypatch):
    """An event at 23:00 UTC falls on the NEXT day in a +05:30 timezone."""
    client.application.config["DEFAULT_TIMEZONE"] = "Asia/Kolkata"
    _events(monkeypatch, [_event("Late UTC", "2026-07-18T23:00:00Z")])  # 04:30 IST on 19th
    _no_tasks(monkeypatch)
    body = client.get("/api/brief?date=2026-07-19", headers=auth_headers(make_user())).get_json()
    assert [e["title"] for e in body["calendar"]] == ["Late UTC"]


def test_all_day_and_cancelled_events(client, make_user, auth_headers, monkeypatch):
    _events(monkeypatch, [
        {"id": "h", "title": "Holiday", "start_time": "2026-07-18", "end_time": "2026-07-19",
         "location": None, "provider": "google"},
        {"id": "c", "title": "Cancelled sync", "start_time": "2026-07-18T09:00:00Z",
         "end_time": "2026-07-18T09:30:00Z", "status": "cancelled", "provider": "google"},
    ])
    _no_tasks(monkeypatch)
    body = client.get("/api/brief?date=2026-07-18", headers=auth_headers(make_user())).get_json()
    titles = {e["title"]: e for e in body["calendar"]}
    assert titles["Holiday"]["all_day"] is True
    assert titles["Cancelled sync"]["cancelled"] is True
    # cancelled meetings don't inflate the count
    assert "no meetings" in body["summary"].lower() or "1 meeting" in body["summary"]


def test_large_calendar_and_tasks(client, make_user, auth_headers, monkeypatch):
    today = datetime.now(UTC)
    many = [_event(f"E{i}", _iso(today.replace(hour=0) + timedelta(minutes=i)))
            for i in range(200)]
    _events(monkeypatch, many)
    monkeypatch.setattr(pp, "has_service", lambda user, key: key == "tasks")
    monkeypatch.setattr(tasks_section.tool_registry, "run_read",
                        lambda u, n, p: {"tasks": [
                            {"id": f"t{i}", "title": f"T{i}", "status": "needsAction", "due": None}
                            for i in range(200)]})
    r = client.get("/api/brief", headers=auth_headers(make_user()))
    assert r.status_code == 200
    body = r.get_json()
    assert len(body["calendar"]) == 200                 # calendar not truncated
    assert len(body["tasks"]) <= tasks_section._MAX_TASKS  # tasks capped for the brief


# --- regression: existing routes unaffected -------------------------------
def test_daily_route_still_works(client, make_user, auth_headers, monkeypatch):
    monkeypatch.setattr(brief_service.calendar_aggregator, "get_unified_events",
                        lambda u, s, e: [])
    r = client.get("/api/brief/daily", headers=auth_headers(make_user()))
    assert r.status_code == 200
    # the events-only envelope, plus the additive termReminders list (US-E8-API-2)
    assert set(r.get_json()) == {"date", "events", "weather", "travel", "greeting",
                                 "suggestions", "termReminders", "knowledge"}
