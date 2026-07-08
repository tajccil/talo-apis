"""Calendar aggregator: merge, dedupe, sort, resilience (US-E1-API-5)."""
from app.calendar import calendar_aggregator as agg
from app.models import IosSyncedEvent


def _evt(provider, start, title, end="", location=None):
    return {"id": f"{provider}-{start}", "title": title, "start_time": start,
            "end_time": end, "location": location, "provider": provider}


def test_get_unified_events_merges_multiple_providers(app):
    google = lambda: [_evt("google", "2026-07-11T09:00:00Z", "Standup")]
    microsoft = lambda: [_evt("microsoft", "2026-07-11T11:00:00Z", "1:1")]
    merged = agg.merge_events([google, microsoft])
    titles = {e["title"] for e in merged}
    assert titles == {"Standup", "1:1"}
    assert len(merged) == 2


def test_get_unified_events_dedupes_same_time_and_title(app):
    # Same start_time + title from two providers -> one row, higher-priority kept.
    ios = lambda: [_evt("ios", "2026-07-11T09:00:00Z", "Team Sync")]
    google = lambda: [_evt("google", "2026-07-11T09:00:00Z", "team sync")]  # case-insensitive
    merged = agg.merge_events([ios, google])
    assert len(merged) == 1
    assert merged[0]["provider"] == "google"  # google outranks ios


def test_get_unified_events_sorted_by_start_time(app):
    source = lambda: [
        _evt("google", "2026-07-11T15:00:00Z", "Late"),
        _evt("google", "2026-07-11T08:00:00Z", "Early"),
        _evt("google", "2026-07-11T12:00:00Z", "Midday"),
    ]
    merged = agg.merge_events([source])
    assert [e["title"] for e in merged] == ["Early", "Midday", "Late"]


def test_get_unified_events_continues_when_one_provider_fails(app):
    def boom():
        raise RuntimeError("Microsoft Graph timed out")

    good = lambda: [_evt("google", "2026-07-11T09:00:00Z", "Survives")]
    merged = agg.merge_events([boom, good])
    assert [e["title"] for e in merged] == ["Survives"]


def test_get_unified_events_empty_when_no_connections(app, make_user):
    user = make_user()  # no connected calendars, no iOS events
    assert agg.get_unified_events(user) == []


def test_events_endpoint_includes_ios_events(client, make_user, auth_headers):
    user = make_user()
    IosSyncedEvent(user_id=str(user.id), title="School run",
                   start_time="2026-07-11T08:00:00Z", end_time="2026-07-11T08:30:00Z").save()
    r = client.get("/api/calendar/events", headers=auth_headers(user))
    assert r.status_code == 200
    body = r.get_json()
    assert body["count"] == 1
    assert body["events"][0]["title"] == "School run"
    assert body["events"][0]["provider"] == "ios"


def test_events_endpoint_requires_auth(client):
    assert client.get("/api/calendar/events").status_code == 401
