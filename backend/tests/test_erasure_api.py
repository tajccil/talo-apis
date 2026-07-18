"""Tests for the account/profile erasure endpoint (US-E2-API-3, CAT 12).

Verification is by password re-confirmation (``{"password": "..."}``), so the
fixtures below create a user *with* a password set (the shared ``make_user``
fixture makes OAuth-only users). Two collections named by the acceptance
criteria — ``Suggestion`` (US-E4-API-1) and ``ActivityLog`` (US-E5-API-1) — do
not exist yet, so their dedicated tests skip honestly via ``importorskip``;
``test_erasure_skips_missing_models`` is the real proof that their absence never
breaks the endpoint.
"""
from __future__ import annotations

import pytest

from app.auth.password_service import hash_password
from app.auth.session import issue_session_token
from app.models.erasure_audit import ErasureAudit
from app.models.family_member import FamilyMember
from app.models.profile import Profile

PASSWORD = "correct-horse-battery"


@pytest.fixture()
def user(make_user):
    """A user with a password set (erasure requires password re-confirmation)."""
    u = make_user(email="parent@example.com")
    u.password_hash = hash_password(PASSWORD)
    u.save()
    return u


def _seed_household(client, headers):
    """Seed a profile plus two children (one active, one soft-deleted)."""
    client.put("/api/profile", json={"display_name": "Lucy", "postcode": "EH1 1AA"}, headers=headers)
    client.post("/api/family-members",
                json={"name": "Sam", "relationship": "child", "date_of_birth": "2018-05-01"},
                headers=headers)
    drop = client.post("/api/family-members", json={"name": "Alex"}, headers=headers).get_json()["id"]
    client.delete(f"/api/family-members/{drop}", headers=headers)


def _erase(client, headers, password=PASSWORD):
    return client.delete("/api/profile/erasure", json={"password": password}, headers=headers)


def test_erasure_requires_auth(client):
    """No credentials -> 401, before any body/password handling."""
    r = client.delete("/api/profile/erasure", json={"password": PASSWORD})
    assert r.status_code == 401


def test_erasure_password_verification(client, user, auth_headers):
    """A wrong password -> 403 with the exact documented body; nothing deleted."""
    headers = auth_headers(user)
    _seed_household(client, headers)

    r = _erase(client, headers, password="wrong-password")
    assert r.status_code == 403
    assert r.get_json() == {"error": "Password verification failed."}
    # No data removed on a failed verification.
    assert Profile.objects(user_id=str(user.id)).count() == 1
    assert FamilyMember.objects(user_id=str(user.id)).count() == 2  # incl. soft-deleted


def test_erasure_rejects_non_string_password(client, user, auth_headers):
    """A malformed (non-string) password lands in the 403 path, not a 500."""
    headers = auth_headers(user)
    _seed_household(client, headers)

    r = client.delete("/api/profile/erasure", json={"password": 123}, headers=headers)
    assert r.status_code == 403
    assert r.get_json() == {"error": "Password verification failed."}
    assert Profile.objects(user_id=str(user.id)).count() == 1


def test_erasure_deletes_profile(client, user, auth_headers):
    headers = auth_headers(user)
    _seed_household(client, headers)
    assert Profile.objects(user_id=str(user.id)).count() == 1

    r = _erase(client, headers)
    assert r.status_code == 200, r.get_json()
    assert r.get_json() == {"success": True, "message": "Account data erased successfully."}
    assert Profile.objects(user_id=str(user.id)).count() == 0


def test_erasure_deletes_family_members(client, user, auth_headers):
    """HARD delete of ALL family members — including the soft-deleted child's
    record (full-severity erasure of children's data, no soft-retention)."""
    headers = auth_headers(user)
    _seed_household(client, headers)
    assert FamilyMember.objects(user_id=str(user.id)).count() == 2

    assert _erase(client, headers).status_code == 200
    assert FamilyMember.objects(user_id=str(user.id)).count() == 0


def test_erasure_deletes_suggestions(client, user, auth_headers):
    """Suggestion (US-E4-API-1) is not implemented yet — skip until it lands.

    ``test_erasure_skips_missing_models`` proves its absence is handled.
    """
    Suggestion = pytest.importorskip("app.models.suggestion").Suggestion
    headers = auth_headers(user)
    _seed_household(client, headers)
    Suggestion(user_id=str(user.id)).save()
    assert Suggestion.objects(user_id=str(user.id)).count() == 1

    assert _erase(client, headers).status_code == 200
    assert Suggestion.objects(user_id=str(user.id)).count() == 0


def test_erasure_deletes_activity_log(client, user, auth_headers):
    """ActivityLog (US-E5-API-1) is not implemented yet — skip until it lands."""
    ActivityLog = pytest.importorskip("app.models.activity_log").ActivityLog
    headers = auth_headers(user)
    _seed_household(client, headers)
    ActivityLog(user_id=str(user.id)).save()
    assert ActivityLog.objects(user_id=str(user.id)).count() == 1

    assert _erase(client, headers).status_code == 200
    assert ActivityLog.objects(user_id=str(user.id)).count() == 0


def test_erasure_skips_missing_models(client, user, auth_headers):
    """Erasure succeeds even though Suggestion/ActivityLog models are absent.

    The endpoint returns 200 and writes exactly one audit record; the cascade
    silently skips the collections whose models don't exist in this codebase.
    """
    headers = auth_headers(user)
    _seed_household(client, headers)

    r = _erase(client, headers)
    assert r.status_code == 200
    assert r.get_json()["success"] is True
    assert ErasureAudit.objects().count() == 1


def test_erasure_writes_non_personal_audit(client, user, auth_headers):
    """Exactly one audit record, containing no PII (id/email hashed away)."""
    headers = auth_headers(user)
    _seed_household(client, headers)
    assert _erase(client, headers).status_code == 200

    audits = list(ErasureAudit.objects())
    assert len(audits) == 1
    audit = audits[0]
    assert audit.event == "account_erased"
    # Household counts are recorded; the cascade also covers the knowledge base +
    # sync-state collections (0 here since none were seeded), so assert on the
    # household subset rather than exact equality.
    assert audit.deleted_counts["profiles"] == 1
    assert audit.deleted_counts["family_members"] == 2
    assert "knowledge_items" in audit.deleted_counts
    assert "sync_states" in audit.deleted_counts
    # No PII: raw user id / email appear nowhere in the record.
    assert audit.hashed_user_id != str(user.id)
    assert len(audit.hashed_user_id) == 64  # sha256 hex
    serialized = str(audit.to_public_dict())
    assert str(user.id) not in serialized
    assert user.email not in serialized


def test_erasure_invalidates_sessions(client, user, auth_headers):
    """Session invalidation IS implemented (session_epoch bump). The token used
    for the erasure call is dead on its very next request."""
    headers = auth_headers(user)  # minted at epoch 0
    _seed_household(client, headers)

    assert _erase(client, headers).status_code == 200
    # Same token, immediately afterward -> every session signed out.
    assert client.get("/api/profile", headers=headers).status_code == 401
    assert client.get("/api/family-members", headers=headers).status_code == 401


def test_erasure_is_idempotent(client, user, auth_headers):
    """A second erasure (with a fresh post-bump token) is safe and deletes nothing."""
    headers = auth_headers(user)
    _seed_household(client, headers)
    assert _erase(client, headers).status_code == 200

    user.reload()
    fresh = {"Authorization": f"Bearer {issue_session_token(user)}"}
    r = _erase(client, fresh)
    assert r.status_code == 200
    assert ErasureAudit.objects().count() == 2
