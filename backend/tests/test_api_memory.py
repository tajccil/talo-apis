"""`/api/chat/memory` — owner-scoped CRUD over long-term user memory."""
from __future__ import annotations


def test_requires_auth(client):
    assert client.get("/api/chat/memory").status_code == 401


def test_create_list_update_delete(client, make_user, auth_headers):
    headers = auth_headers(make_user())

    r = client.post("/api/chat/memory", json={"category": "tone", "content": "casual"}, headers=headers)
    assert r.status_code == 201, r.get_json()
    memory_id = r.get_json()["memory_id"]

    r = client.get("/api/chat/memory", headers=headers)
    assert r.status_code == 200
    assert [m["content"] for m in r.get_json()["memories"]] == ["casual"]

    r = client.patch(f"/api/chat/memory/{memory_id}", json={"content": "formal"}, headers=headers)
    assert r.status_code == 200
    assert r.get_json()["content"] == "formal"

    r = client.delete(f"/api/chat/memory/{memory_id}", headers=headers)
    assert r.status_code == 200
    assert client.get("/api/chat/memory", headers=headers).get_json()["memories"] == []


def test_create_requires_category_and_content(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    r = client.post("/api/chat/memory", json={"category": "tone"}, headers=headers)
    assert r.status_code == 400


def test_cross_user_isolation(client, make_user, auth_headers):
    headers_a = auth_headers(make_user(email="a@example.com"))
    headers_b = auth_headers(make_user(email="b@example.com"))

    r = client.post("/api/chat/memory", json={"category": "tone", "content": "a's fact"}, headers=headers_a)
    memory_id = r.get_json()["memory_id"]

    # user B cannot see, edit, or delete user A's memory.
    assert client.get("/api/chat/memory", headers=headers_b).get_json()["memories"] == []
    assert client.patch(f"/api/chat/memory/{memory_id}", json={"content": "hijacked"}, headers=headers_b).status_code == 404
    assert client.delete(f"/api/chat/memory/{memory_id}", headers=headers_b).status_code == 404

    # and it's still intact for user A.
    assert client.get("/api/chat/memory", headers=headers_a).get_json()["memories"][0]["content"] == "a's fact"


def test_filter_by_category(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    client.post("/api/chat/memory", json={"category": "tone", "content": "casual"}, headers=headers)
    client.post("/api/chat/memory", json={"category": "company", "content": "Acme"}, headers=headers)

    r = client.get("/api/chat/memory?category=company", headers=headers)
    contents = [m["content"] for m in r.get_json()["memories"]]
    assert contents == ["Acme"]
