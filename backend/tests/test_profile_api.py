"""Tests for the profile API (US-E2-API-1 + US-E2-API-2)."""
from __future__ import annotations

import pytest

from app.models.profile import Profile


@pytest.fixture()
def user(make_user):
    return make_user(email="parent@example.com")


def test_requires_auth(client):
    assert client.get("/api/profile").status_code == 401
    assert client.put("/api/profile", json={"display_name": "Lucy"}).status_code == 401


def test_get_returns_default_when_none(client, user, auth_headers):
    r = client.get("/api/profile", headers=auth_headers(user))
    assert r.status_code == 200
    body = r.get_json()
    assert body["exists"] is False
    assert body["id"] is None
    assert body["country_code"] == "GB"
    assert body["locale"] == "en-GB"
    # A GET must not create a row.
    assert Profile.objects().count() == 0


def test_put_creates_and_updates(client, user, auth_headers):
    headers = auth_headers(user)
    r = client.put("/api/profile", json={"display_name": "Lucy"}, headers=headers)
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["display_name"] == "Lucy"
    assert r.get_json()["exists"] is True
    assert Profile.objects(user_id=str(user.id)).count() == 1

    # Second PUT updates the same single row (idempotent upsert, not a duplicate).
    r = client.put(
        "/api/profile",
        json={"display_name": "Lucy Smith", "partner_name": "Sam"},
        headers=headers,
    )
    assert r.status_code == 200
    assert r.get_json()["display_name"] == "Lucy Smith"
    assert r.get_json()["partner_name"] == "Sam"
    assert Profile.objects(user_id=str(user.id)).count() == 1

    r = client.get("/api/profile", headers=headers)
    assert r.get_json()["display_name"] == "Lucy Smith"


def test_put_rejects_missing_display_name(client, user, auth_headers):
    r = client.put("/api/profile", json={"partner_name": "Sam"}, headers=auth_headers(user))
    assert r.status_code == 400
    body = r.get_json()
    assert body["error"] == "validation_error"
    assert "display_name" in body["details"]
    # No partial save.
    assert Profile.objects(user_id=str(user.id)).count() == 0


def test_put_empty_display_name_rejected(client, user, auth_headers):
    r = client.put("/api/profile", json={"display_name": "   "}, headers=auth_headers(user))
    assert r.status_code == 400
    assert Profile.objects().count() == 0


def test_stores_country_locale_postcode(client, user, auth_headers):
    r = client.put(
        "/api/profile",
        json={"display_name": "Lucy", "country_code": "GB", "postcode": "EH1 1AA", "locale": "en-GB"},
        headers=auth_headers(user),
    )
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert body["country_code"] == "GB"
    assert body["postcode"] == "EH1 1AA"
    assert body["locale"] == "en-GB"


def test_defaults_to_gb_when_unset(client, user, auth_headers):
    r = client.put("/api/profile", json={"display_name": "Lucy"}, headers=auth_headers(user))
    assert r.get_json()["country_code"] == "GB"
    assert r.get_json()["locale"] == "en-GB"


def test_rejects_invalid_country_code(client, user, auth_headers):
    r = client.put(
        "/api/profile",
        json={"display_name": "Lucy", "country_code": "XX"},
        headers=auth_headers(user),
    )
    assert r.status_code == 400
    assert "country_code" in r.get_json()["details"]
    # Rejected wholesale — no partial save even though display_name was valid.
    assert Profile.objects(user_id=str(user.id)).count() == 0


def test_country_code_lowercase_is_normalized(client, user, auth_headers):
    r = client.put(
        "/api/profile",
        json={"display_name": "Lucy", "country_code": "gb"},
        headers=auth_headers(user),
    )
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["country_code"] == "GB"


def test_rejects_invalid_locale(client, user, auth_headers):
    r = client.put(
        "/api/profile",
        json={"display_name": "Lucy", "locale": "english"},
        headers=auth_headers(user),
    )
    assert r.status_code == 400
    assert "locale" in r.get_json()["details"]


def test_rejects_implausible_uk_postcode(client, user, auth_headers):
    r = client.put(
        "/api/profile",
        json={"display_name": "Lucy", "country_code": "GB", "postcode": "NOT A POSTCODE!!"},
        headers=auth_headers(user),
    )
    assert r.status_code == 400
    assert "postcode" in r.get_json()["details"]


def test_non_uk_postcode_uses_loose_validation(client, user, auth_headers):
    r = client.put(
        "/api/profile",
        json={"display_name": "Al", "country_code": "US", "postcode": "10001"},
        headers=auth_headers(user),
    )
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["postcode"] == "10001"


def test_blank_postcode_clears_field(client, user, auth_headers):
    headers = auth_headers(user)
    client.put(
        "/api/profile",
        json={"display_name": "Lucy", "country_code": "GB", "postcode": "EH1 1AA"},
        headers=headers,
    )
    r = client.put(
        "/api/profile",
        json={"display_name": "Lucy", "postcode": ""},
        headers=headers,
    )
    assert r.status_code == 200
    assert r.get_json()["postcode"] is None


def test_concurrent_first_put_resolves_to_single_row(app, user, monkeypatch):
    """A first-write race (two PUTs both see no profile) must not 500 or duplicate.

    Simulate it: force the create branch (get_profile → None) while the "winning"
    concurrent request has already inserted the row, so the save hits the unique
    index and the recovery path updates the existing row instead.
    """
    from app.services import profile_service as ps

    real_get = ps.get_profile
    state = {"forced": False}

    def fake_get(u):
        # Return None exactly once (the stale read that drives the create branch),
        # then behave normally so recovery can find the winner.
        if not state["forced"]:
            state["forced"] = True
            return None
        return real_get(u)

    # The concurrent "winner" row already exists.
    Profile(user_id=str(user.id), display_name="Winner").save()
    monkeypatch.setattr(ps, "get_profile", fake_get)

    profile, errors = ps.upsert_profile(user, {"display_name": "Ours"})
    assert errors == {}
    assert profile.display_name == "Ours"
    assert Profile.objects(user_id=str(user.id)).count() == 1


def test_profile_is_scoped_per_user(client, make_user, auth_headers):
    a = make_user(email="a@example.com")
    b = make_user(email="b@example.com")
    client.put("/api/profile", json={"display_name": "Alice"}, headers=auth_headers(a))
    # B has no profile of their own and never sees A's.
    r = client.get("/api/profile", headers=auth_headers(b))
    assert r.get_json()["exists"] is False
    assert Profile.objects().count() == 1
