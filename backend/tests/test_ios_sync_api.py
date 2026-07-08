"""iOS EventKit sync endpoint (US-E1-API-6)."""
from app.models import IosSyncedEvent


def _events(n=2):
    return [
        {
            "title": f"Event {i}",
            "start_time": f"2026-07-1{i}T09:00:00Z",
            "end_time": f"2026-07-1{i}T10:00:00Z",
            "location": "Home",
        }
        for i in range(1, n + 1)
    ]


def _live(uid):
    return IosSyncedEvent.objects(user_id=uid, deleted_at=None).count()


def test_ios_sync_requires_auth(client):
    r = client.post("/api/calendar/ios-sync", json={"events": _events()})
    assert r.status_code == 401
    assert IosSyncedEvent.objects().count() == 0


def test_ios_sync_stores_events(client, make_user, auth_headers):
    user = make_user()
    r = client.post("/api/calendar/ios-sync", json={"events": _events(2)}, headers=auth_headers(user))
    assert r.status_code == 200
    assert r.get_json()["synced"] == 2
    assert _live(str(user.id)) == 2


def test_ios_sync_replaces_previous_batch_not_duplicates(client, make_user, auth_headers):
    user = make_user()
    headers = auth_headers(user)
    client.post("/api/calendar/ios-sync", json={"events": _events(3)}, headers=headers)
    # Re-sync with a smaller batch -> only the new batch is live, no duplicates.
    r = client.post("/api/calendar/ios-sync", json={"events": _events(1)}, headers=headers)
    assert r.status_code == 200
    assert _live(str(user.id)) == 1
    # The prior rows are retained but soft-deleted (not live).
    assert IosSyncedEvent.objects(user_id=str(user.id)).count() == 4


def test_ios_sync_rejects_malformed_payload(client, make_user, auth_headers):
    user = make_user()
    bad = [{"title": "No times"}]  # missing start_time/end_time
    r = client.post("/api/calendar/ios-sync", json={"events": bad}, headers=auth_headers(user))
    assert r.status_code == 400
    assert r.get_json()["error"] == "invalid_event"
    assert IosSyncedEvent.objects().count() == 0  # no partial write


def test_ios_sync_rejects_non_list_events(client, make_user, auth_headers):
    user = make_user()
    r = client.post("/api/calendar/ios-sync", json={"events": "nope"}, headers=auth_headers(user))
    assert r.status_code == 400
    assert r.get_json()["error"] == "invalid_payload"


def test_ios_sync_empty_batch_clears_events(client, make_user, auth_headers):
    user = make_user()
    headers = auth_headers(user)
    client.post("/api/calendar/ios-sync", json={"events": _events(2)}, headers=headers)
    r = client.post("/api/calendar/ios-sync", json={"events": []}, headers=headers)
    assert r.status_code == 200
    assert _live(str(user.id)) == 0
