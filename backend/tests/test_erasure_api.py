"""Tests for the account/household erasure endpoint (US-E2-API-3, CAT 12)."""
from __future__ import annotations

import pytest

from app.auth.session import issue_session_token
from app.models.erasure_audit import ErasureAudit
from app.models.family_member import FamilyMember
from app.models.profile import Profile


@pytest.fixture()
def user(make_user):
    return make_user(email="parent@example.com")


def _seed_household(client, headers):
    client.put("/api/profile", json={"display_name": "Lucy", "postcode": "EH1 1AA"}, headers=headers)
    # A child (personal data with a date_of_birth) plus a soft-deleted child.
    client.post("/api/family-members",
                json={"name": "Sam", "relationship": "child", "date_of_birth": "2018-05-01"},
                headers=headers)
    drop = client.post("/api/family-members", json={"name": "Alex"}, headers=headers).get_json()["id"]
    client.delete(f"/api/family-members/{drop}", headers=headers)


def test_requires_auth(client):
    assert client.delete("/api/profile/erasure", json={"confirm_email": "x@example.com"}).status_code == 401


def test_requires_confirmation(client, user, auth_headers):
    headers = auth_headers(user)
    _seed_household(client, headers)
    r = client.delete("/api/profile/erasure", json={}, headers=headers)
    assert r.status_code == 400
    assert r.get_json()["error"] == "confirmation_required"
    # Nothing deleted.
    assert Profile.objects(user_id=str(user.id)).count() == 1


def test_rejects_confirmation_mismatch(client, user, auth_headers):
    headers = auth_headers(user)
    _seed_household(client, headers)
    r = client.delete("/api/profile/erasure", json={"confirm_email": "wrong@example.com"}, headers=headers)
    assert r.status_code == 400
    assert r.get_json()["error"] == "confirmation_mismatch"
    assert Profile.objects(user_id=str(user.id)).count() == 1
    assert FamilyMember.objects(user_id=str(user.id)).count() == 2  # incl. soft-deleted


def test_deletes_profile_and_family_members(client, user, auth_headers):
    headers = auth_headers(user)
    _seed_household(client, headers)
    assert Profile.objects(user_id=str(user.id)).count() == 1
    assert FamilyMember.objects(user_id=str(user.id)).count() == 2

    r = client.delete("/api/profile/erasure", json={"confirm_email": "PARENT@example.com"}, headers=headers)
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["erased"] is True
    assert r.get_json()["deleted_counts"] == {"profiles": 1, "family_members": 2}

    # HARD delete — no rows survive, including the soft-deleted child's record
    # (full-severity erasure of children's data, no soft-retention).
    assert Profile.objects(user_id=str(user.id)).count() == 0
    assert FamilyMember.objects(user_id=str(user.id)).count() == 0


def test_writes_non_personal_audit_record(client, user, auth_headers):
    headers = auth_headers(user)
    _seed_household(client, headers)
    client.delete("/api/profile/erasure", json={"confirm_email": user.email}, headers=headers)

    audits = list(ErasureAudit.objects())
    assert len(audits) == 1
    audit = audits[0]
    assert audit.event == "account_erased"
    assert audit.deleted_counts == {"profiles": 1, "family_members": 2}
    # No PII: the raw user id / email appear nowhere in the record.
    assert audit.hashed_user_id != str(user.id)
    assert len(audit.hashed_user_id) == 64  # sha256 hex
    serialized = str(audit.to_public_dict())
    assert str(user.id) not in serialized
    assert user.email not in serialized


def test_invalidates_active_session(client, user, auth_headers):
    headers = auth_headers(user)  # token minted at epoch 0
    _seed_household(client, headers)

    # The same token is still valid for the erasure call itself...
    assert client.delete("/api/profile/erasure", json={"confirm_email": user.email}, headers=headers).status_code == 200
    # ...but is dead immediately afterward (epoch bumped) — every session signed out.
    assert client.get("/api/profile", headers=headers).status_code == 401
    assert client.get("/api/family-members", headers=headers).status_code == 401


def test_erasure_is_idempotent(client, user, auth_headers):
    headers = auth_headers(user)
    _seed_household(client, headers)
    assert client.delete("/api/profile/erasure", json={"confirm_email": user.email}, headers=headers).status_code == 200

    # Re-issue a fresh (post-bump) token and erase again: safe, deletes nothing.
    user.reload()
    fresh = {"Authorization": f"Bearer {issue_session_token(user)}"}
    r = client.delete("/api/profile/erasure", json={"confirm_email": user.email}, headers=fresh)
    assert r.status_code == 200
    assert r.get_json()["deleted_counts"] == {"profiles": 0, "family_members": 0}
    assert ErasureAudit.objects().count() == 2
