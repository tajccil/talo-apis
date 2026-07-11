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
    # The stable contract native builds against before US-E3-API-2/-3 land.
    assert set(body) == {"date", "events", "weather", "travel", "greeting", "suggestions"}
    assert body["weather"] is None
    assert body["travel"] is None
    assert body["greeting"] is None
    assert body["suggestions"] == []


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
