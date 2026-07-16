"""Tests for the family-members API (US-E2-API-1)."""
from __future__ import annotations

import pytest

from app.models.family_member import FamilyMember


@pytest.fixture()
def user(make_user):
    return make_user(email="parent@example.com")


def _create(client, headers, **body):
    body.setdefault("name", "Sam")
    return client.post("/api/family-members", json=body, headers=headers)


def test_requires_auth(client):
    assert client.get("/api/family-members").status_code == 401
    assert client.post("/api/family-members", json={"name": "Sam"}).status_code == 401


def test_empty_list(client, user, auth_headers):
    r = client.get("/api/family-members", headers=auth_headers(user))
    assert r.status_code == 200
    assert r.get_json()["family_members"] == []


def test_crud_scoped_to_user(client, user, auth_headers):
    headers = auth_headers(user)
    r = _create(client, headers, name="Sam", relationship="child", date_of_birth="2018-05-01", school="Oak Primary")
    assert r.status_code == 201, r.get_json()
    member = r.get_json()
    assert member["name"] == "Sam"
    assert member["relationship"] == "child"
    assert member["date_of_birth"] == "2018-05-01"
    assert member["school"] == "Oak Primary"
    member_id = member["id"]
    # Row is linked to the owning user.
    assert FamilyMember.objects(user_id=str(user.id)).count() == 1

    r = client.get("/api/family-members", headers=headers)
    assert [m["name"] for m in r.get_json()["family_members"]] == ["Sam"]

    r = client.patch(f"/api/family-members/{member_id}", json={"school": "Elm Primary"}, headers=headers)
    assert r.status_code == 200
    assert r.get_json()["school"] == "Elm Primary"


def test_name_required_on_create(client, user, auth_headers):
    r = client.post("/api/family-members", json={"relationship": "child"}, headers=auth_headers(user))
    assert r.status_code == 400
    assert "name" in r.get_json()["details"]
    assert FamilyMember.objects().count() == 0


def test_relationship_defaults_to_child(client, user, auth_headers):
    r = _create(client, auth_headers(user), name="Sam")
    assert r.get_json()["relationship"] == "child"


def test_delete_is_soft_not_hard(client, user, auth_headers):
    headers = auth_headers(user)
    member_id = _create(client, headers, name="Sam").get_json()["id"]

    r = client.delete(f"/api/family-members/{member_id}", headers=headers)
    assert r.status_code == 200
    assert r.get_json()["deleted"] is True

    # Row still physically present (soft delete), but stamped deleted_at.
    assert FamilyMember.objects(user_id=str(user.id)).count() == 1
    assert FamilyMember.objects(user_id=str(user.id), deleted_at=None).count() == 0
    assert FamilyMember.objects(id=member_id).first().deleted_at is not None


def test_list_excludes_soft_deleted(client, user, auth_headers):
    headers = auth_headers(user)
    keep = _create(client, headers, name="Sam").get_json()["id"]
    drop = _create(client, headers, name="Alex").get_json()["id"]
    client.delete(f"/api/family-members/{drop}", headers=headers)

    r = client.get("/api/family-members", headers=headers)
    names = [m["name"] for m in r.get_json()["family_members"]]
    assert names == ["Sam"]
    assert keep  # sanity


def test_delete_twice_returns_404(client, user, auth_headers):
    headers = auth_headers(user)
    member_id = _create(client, headers, name="Sam").get_json()["id"]
    assert client.delete(f"/api/family-members/{member_id}", headers=headers).status_code == 200
    # Already soft-deleted → no longer visible → 404 (idempotent from the client's view).
    assert client.delete(f"/api/family-members/{member_id}", headers=headers).status_code == 404


def test_cannot_access_other_users_rows(client, make_user, auth_headers):
    a = make_user(email="a@example.com")
    b = make_user(email="b@example.com")
    member_id = _create(client, auth_headers(a), name="Sam").get_json()["id"]

    # B cannot see, patch, or delete A's member.
    assert client.get("/api/family-members", headers=auth_headers(b)).get_json()["family_members"] == []
    assert client.patch(f"/api/family-members/{member_id}", json={"name": "X"}, headers=auth_headers(b)).status_code == 404
    assert client.delete(f"/api/family-members/{member_id}", headers=auth_headers(b)).status_code == 404
    # A's row is untouched.
    assert FamilyMember.objects(id=member_id).first().name == "Sam"


def test_rejects_malformed_date_of_birth(client, user, auth_headers):
    r = _create(client, auth_headers(user), name="Sam", date_of_birth="01/05/2018")
    assert r.status_code == 400
    assert "date_of_birth" in r.get_json()["details"]
    assert FamilyMember.objects().count() == 0


def test_rejects_future_date_of_birth(client, user, auth_headers):
    r = _create(client, auth_headers(user), name="Sam", date_of_birth="2999-01-01")
    assert r.status_code == 400
    assert "date_of_birth" in r.get_json()["details"]


def test_patch_unknown_member_404(client, user, auth_headers):
    # Well-formed but unknown ObjectId, and a malformed id, both 404 (no leak, no 500).
    assert client.patch("/api/family-members/64b5f0000000000000000000", json={"name": "X"},
                        headers=auth_headers(user)).status_code == 404
    assert client.patch("/api/family-members/not-an-id", json={"name": "X"},
                        headers=auth_headers(user)).status_code == 404
