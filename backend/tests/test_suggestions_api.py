"""Tests for the suggestion lifecycle API (US-E4-API-1).

Suggestions are created by the engine (US-E4-API-2), not by users, so tests
seed a ``Suggestion`` directly via the model rather than through a create
endpoint -- there isn't one.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.models.suggestion import STATUS_DISPLAYED, STATUS_GENERATED, Suggestion


@pytest.fixture()
def user(make_user):
    return make_user(email="parent@example.com")


def _seed(user, **overrides) -> Suggestion:
    fields = {
        "user_id": str(user.id), "source": "calendar_schedule",
        "title": "Back-to-back meetings", "short_message": "You have back-to-back meetings.",
        "priority": 5,
    }
    fields.update(overrides)
    return Suggestion(**fields).save()


def test_requires_auth(client):
    assert client.get("/api/suggestions").status_code == 401
    assert client.post("/api/suggestions/64b5f0000000000000000000/accept").status_code == 401


def test_empty_list(client, user, auth_headers):
    r = client.get("/api/suggestions", headers=auth_headers(user))
    assert r.status_code == 200
    assert r.get_json()["suggestions"] == []


def test_lifecycle_view_accept(client, user, auth_headers):
    headers = auth_headers(user)
    s = _seed(user)
    assert s.status == STATUS_GENERATED

    r = client.post(f"/api/suggestions/{s.id}/view", headers=headers)
    assert r.status_code == 200
    assert r.get_json()["status"] == "viewed"

    r = client.post(f"/api/suggestions/{s.id}/accept", headers=headers)
    assert r.status_code == 200
    body = r.get_json()
    # Without connected calendar, phrase execution answers but does not complete.
    assert body["status"] in ("accepted", "completed")
    assert "execution" in body
    assert isinstance(body["execution"], dict)


def test_lifecycle_dismiss(client, user, auth_headers):
    s = _seed(user)
    r = client.post(f"/api/suggestions/{s.id}/dismiss", headers=auth_headers(user))
    assert r.status_code == 200
    assert r.get_json()["status"] == "dismissed"


def test_complete_transition(client, user, auth_headers):
    """Epic E5: complete() only reachable from accepted (per the model's
    allowed-transitions table), and records an activity log entry."""
    from app.models.activity_log import ActivityLog

    headers = auth_headers(user)
    s = _seed(user, source="gift_reminder", metadata={})  # no default phrase
    # Can't complete a freshly-generated suggestion -- must accept first.
    r = client.post(f"/api/suggestions/{s.id}/complete", headers=headers)
    assert r.status_code == 409

    r = client.post(f"/api/suggestions/{s.id}/accept", headers=headers)
    assert r.status_code == 200
    body = r.get_json()
    if body["status"] == "accepted":
        r = client.post(f"/api/suggestions/{s.id}/complete", headers=headers)
        assert r.status_code == 200
        assert r.get_json()["status"] == "completed"
    else:
        assert body["status"] == "completed"

    entries = ActivityLog.objects(user_id=str(user.id), activity_type="suggestion_completed")
    assert entries.count() == 1
    assert entries.first().suggestion_id == str(s.id)


def test_complete_unknown_and_malformed_id_both_404(client, user, auth_headers):
    headers = auth_headers(user)
    assert client.post("/api/suggestions/64b5f0000000000000000000/complete", headers=headers).status_code == 404
    assert client.post("/api/suggestions/not-an-id/complete", headers=headers).status_code == 404


def test_complete_scoped_to_user(client, make_user, auth_headers):
    a = make_user(email="a@example.com")
    b = make_user(email="b@example.com")
    s = _seed(a, status="accepted")

    r = client.post(f"/api/suggestions/{s.id}/complete", headers=auth_headers(b))
    assert r.status_code == 404
    s.reload()
    assert s.status == "accepted"  # untouched by B


def test_snooze_sets_snoozed_until(client, user, auth_headers):
    s = _seed(user)
    until = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    r = client.post(f"/api/suggestions/{s.id}/snooze", json={"until": until}, headers=auth_headers(user))
    assert r.status_code == 200
    body = r.get_json()
    assert body["status"] == "snoozed"
    assert body["snoozed_until"] is not None


def test_snooze_requires_a_future_until(client, user, auth_headers):
    s = _seed(user)
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    r = client.post(f"/api/suggestions/{s.id}/snooze", json={"until": past}, headers=auth_headers(user))
    assert r.status_code == 400
    s.reload()
    assert s.status == STATUS_GENERATED  # unchanged


def test_snooze_resurfaces_after_time_passes(client, user, auth_headers):
    headers = auth_headers(user)
    # Snooze into the near future via the model directly (bypassing the
    # "must be future" validation) so the test can simulate time passing.
    s = _seed(user, status="snoozed", snoozed_until=datetime.now(timezone.utc) - timedelta(seconds=1))

    r = client.get("/api/suggestions", headers=headers)
    assert r.status_code == 200
    items = r.get_json()["suggestions"]
    assert len(items) == 1
    assert items[0]["status"] == STATUS_DISPLAYED  # resurfaced, not still "snoozed"
    s.reload()
    assert s.status == STATUS_DISPLAYED


def test_rejects_invalid_transition(client, user, auth_headers):
    headers = auth_headers(user)
    s = _seed(user, status="completed")
    r = client.post(f"/api/suggestions/{s.id}/dismiss", headers=headers)
    assert r.status_code == 409
    s.reload()
    assert s.status == "completed"  # unchanged, not a silent no-op


def test_expire(client, user, auth_headers):
    s = _seed(user)
    r = client.post(f"/api/suggestions/{s.id}/expire", headers=auth_headers(user))
    assert r.status_code == 200
    assert r.get_json()["status"] == "expired"


def test_archive_hides_from_default_list_but_not_from_include_archived(client, user, auth_headers):
    headers = auth_headers(user)
    s = _seed(user)
    r = client.post(f"/api/suggestions/{s.id}/archive", headers=headers)
    assert r.status_code == 200
    assert r.get_json()["archived"] is True

    assert client.get("/api/suggestions", headers=headers).get_json()["suggestions"] == []
    shown = client.get("/api/suggestions?include_archived=true", headers=headers).get_json()["suggestions"]
    assert len(shown) == 1


def test_archive_works_from_a_terminal_status(client, user, auth_headers):
    # Archiving is orthogonal to `status` -- must work even once dismissed.
    s = _seed(user, status="dismissed")
    r = client.post(f"/api/suggestions/{s.id}/archive", headers=auth_headers(user))
    assert r.status_code == 200
    assert r.get_json()["status"] == "dismissed"
    assert r.get_json()["archived"] is True


def test_scoped_to_user(client, make_user, auth_headers):
    a = make_user(email="a@example.com")
    b = make_user(email="b@example.com")
    s = _seed(a)

    assert client.get("/api/suggestions", headers=auth_headers(b)).get_json()["suggestions"] == []
    assert client.post(f"/api/suggestions/{s.id}/accept", headers=auth_headers(b)).status_code == 404
    s.reload()
    assert s.status == STATUS_GENERATED  # untouched by B


def test_unknown_and_malformed_id_both_404(client, user, auth_headers):
    headers = auth_headers(user)
    assert client.post("/api/suggestions/64b5f0000000000000000000/accept", headers=headers).status_code == 404
    assert client.post("/api/suggestions/not-an-id/accept", headers=headers).status_code == 404


def test_list_filters_by_status(client, user, auth_headers):
    headers = auth_headers(user)
    _seed(user, source="a", title="A")
    _seed(user, source="b", title="B", status="dismissed")
    items = client.get("/api/suggestions?status=dismissed", headers=headers).get_json()["suggestions"]
    assert [i["source"] for i in items] == ["b"]


def test_generate_endpoint_runs_the_engine(app, client, user, auth_headers, monkeypatch):
    from app.automation import suggestion_engine
    from app.automation.suggestion_rules.base import SuggestionRule

    class _FiresRule(SuggestionRule):
        name = "test_rule"

        def evaluate(self, user, brief_context):
            return self.candidate(user, title="Fires", priority=1)

    monkeypatch.setattr(suggestion_engine, "REGISTERED_RULES", [_FiresRule()])
    r = client.post("/api/suggestions/generate", headers=auth_headers(user))
    assert r.status_code == 200
    body = r.get_json()["suggestion"]
    assert body is not None
    assert body["source"] == "test_rule"
    assert body["status"] == "generated"


def test_generate_endpoint_returns_null_when_nothing_fires(app, client, user, auth_headers, monkeypatch):
    from app.automation import suggestion_engine

    monkeypatch.setattr(suggestion_engine, "REGISTERED_RULES", [])
    r = client.post("/api/suggestions/generate", headers=auth_headers(user))
    assert r.status_code == 200
    assert r.get_json()["suggestion"] is None
