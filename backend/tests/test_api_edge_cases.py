"""Edge cases for endpoint input handling.

Covers the gaps left by the existing suites: query-parameter parsing (nothing
tested `?limit=` before), unknown path segments, and malformed ObjectIds. The
governing rule is that hostile input from a URL or body produces a 4xx, never a
500 and never an unbounded query.
"""
from __future__ import annotations

import pytest

from app.models import AuditLog
from app.models.conversation import Conversation

# A syntactically valid ObjectId that exists in no collection.
MISSING_ID = "0123456789abcdef01234567"
# An empty segment is deliberately absent: "/attachments//file" collapses via
# Werkzeug's merge_slashes redirect (308) before any view runs.
MALFORMED_IDS = ["not-an-objectid", "123", "../../etc/passwd", "%00"]


@pytest.fixture()
def user(make_user):
    return make_user(email="edge@example.com")


@pytest.fixture()
def headers(auth_headers, user):
    return auth_headers(user)


def _seed_audit_logs(user, count):
    for i in range(count):
        AuditLog(user_id=str(user.id), action_name=f"act{i}", connector="gmail").save()


# --- audit: ?limit= ------------------------------------------------------
# Regression: `int(request.args.get("limit", 50) or 50)` raised ValueError on
# non-numeric input (500) and passed 0 straight to Mongo, where .limit(0) means
# *unbounded* -- a pagination bypass.
@pytest.mark.parametrize("bad", ["abc", "1.5", "1e3", "٣", "None", "[]"])
def test_audit_limit_rejects_garbage_without_a_500(client, headers, user, bad):
    _seed_audit_logs(user, 3)
    response = client.get(f"/api/audit/logs?limit={bad}", headers=headers)
    assert response.status_code == 200
    assert len(response.get_json()["logs"]) == 3  # fell back to the default of 50


def test_audit_limit_zero_does_not_disable_the_limit(client, headers, user):
    _seed_audit_logs(user, 7)
    response = client.get("/api/audit/logs?limit=0", headers=headers)
    assert response.status_code == 200
    assert len(response.get_json()["logs"]) == 1  # clamped to minimum=1, not unbounded


def test_audit_limit_negative_is_clamped(client, headers, user):
    _seed_audit_logs(user, 7)
    response = client.get("/api/audit/logs?limit=-5", headers=headers)
    assert len(response.get_json()["logs"]) == 1


def test_audit_limit_is_capped_at_200(client, headers, user):
    _seed_audit_logs(user, 3)
    response = client.get("/api/audit/logs?limit=99999", headers=headers)
    assert response.status_code == 200
    assert len(response.get_json()["logs"]) == 3


def test_audit_limit_blank_and_absent_use_the_default(client, headers, user):
    _seed_audit_logs(user, 3)
    for query in ("", "?limit="):
        assert client.get(f"/api/audit/logs{query}", headers=headers).status_code == 200


def test_audit_limit_honours_a_valid_value(client, headers, user):
    _seed_audit_logs(user, 7)
    response = client.get("/api/audit/logs?limit=2", headers=headers)
    assert len(response.get_json()["logs"]) == 2


# --- chat: ?limit= / ?offset= -------------------------------------------
def test_chat_conversation_limit_zero_does_not_disable_the_limit(client, headers, user):
    for _ in range(4):
        Conversation(user_id=str(user.id)).save()
    response = client.get("/api/chat/conversations?limit=0", headers=headers)
    assert len(response.get_json()["conversations"]) == 1


def test_chat_pagination_survives_garbage(client, headers, user):
    Conversation(user_id=str(user.id)).save()
    response = client.get("/api/chat/conversations?limit=abc&offset=xyz", headers=headers)
    assert response.status_code == 200
    assert len(response.get_json()["conversations"]) == 1


def test_chat_offset_beyond_the_end_returns_an_empty_page(client, headers, user):
    Conversation(user_id=str(user.id)).save()
    response = client.get("/api/chat/conversations?offset=500", headers=headers)
    assert response.status_code == 200
    assert response.get_json()["conversations"] == []
    assert response.get_json()["count"] == 1  # total is unaffected by paging


# --- malformed ObjectIds -------------------------------------------------
@pytest.mark.parametrize("bad_id", MALFORMED_IDS)
def test_malformed_conversation_id_is_404_not_500(client, headers, bad_id):
    response = client.get(f"/api/chat/conversations/{bad_id}", headers=headers)
    assert response.status_code == 404


@pytest.mark.parametrize("bad_id", MALFORMED_IDS)
def test_malformed_attachment_id_is_404_not_500(client, headers, bad_id):
    assert client.get(f"/api/chat/attachments/{bad_id}", headers=headers).status_code == 404
    assert client.get(f"/api/chat/attachments/{bad_id}/file", headers=headers).status_code == 404


def test_wellformed_but_absent_conversation_id_is_404(client, headers):
    assert client.get(f"/api/chat/conversations/{MISSING_ID}", headers=headers).status_code == 404


def test_empty_id_segment_collapses_before_reaching_a_view(client, headers):
    """Werkzeug merges the double slash; the view never sees an empty id."""
    assert client.get("/api/chat/attachments//file", headers=headers).status_code == 308
    assert client.get("/api/chat/attachments/", headers=headers).status_code == 404


def test_posting_to_a_malformed_conversation_id_is_404(client, headers):
    response = client.post(
        "/api/chat/conversations/not-an-objectid/messages",
        json={"role": "user", "text": "hi"},
        headers=headers,
    )
    assert response.status_code == 404


# --- chat message body validation ---------------------------------------
@pytest.fixture()
def conversation(user):
    return Conversation(user_id=str(user.id)).save()


@pytest.mark.parametrize("body", [{}, {"role": ""}, {"role": "system"}, {"role": None}, {"role": 7}])
def test_add_message_rejects_a_bad_role(client, headers, conversation, body):
    response = client.post(
        f"/api/chat/conversations/{conversation.id}/messages", json=body, headers=headers
    )
    assert response.status_code == 400
    assert response.get_json()["error"] == "bad_request"


def test_add_message_role_is_case_insensitive(client, headers, conversation):
    response = client.post(
        f"/api/chat/conversations/{conversation.id}/messages",
        json={"role": "USER", "text": "hi"},
        headers=headers,
    )
    assert response.status_code == 201


@pytest.mark.parametrize("result", ["a string", 5, [1, 2]])
def test_add_message_rejects_a_non_object_result(client, headers, conversation, result):
    response = client.post(
        f"/api/chat/conversations/{conversation.id}/messages",
        json={"role": "assistant", "result": result},
        headers=headers,
    )
    assert response.status_code == 400


def test_add_message_with_no_json_body_is_404_or_400(client, headers, conversation):
    """`get_json(silent=True)` yields {} -- must not raise."""
    response = client.post(
        f"/api/chat/conversations/{conversation.id}/messages",
        data="not json",
        content_type="text/plain",
        headers=headers,
    )
    assert response.status_code == 400


# Regression: these three fields took untrusted JSON straight to a StringField or
# a `for` loop. `{"role": 7}` raised AttributeError; a non-list `attachment_ids`
# raised TypeError. Both surfaced as 500s.
@pytest.mark.parametrize("kind", [7, ["a"], {"x": 1}, True])
def test_add_message_ignores_a_non_string_kind(client, headers, conversation, kind):
    response = client.post(
        f"/api/chat/conversations/{conversation.id}/messages",
        json={"role": "user", "text": "hi", "kind": kind},
        headers=headers,
    )
    assert response.status_code == 201
    assert response.get_json()["kind"] is None


@pytest.mark.parametrize("tool", [7, ["a"], {"x": 1}])
def test_add_message_ignores_a_non_string_tool(client, headers, conversation, tool):
    response = client.post(
        f"/api/chat/conversations/{conversation.id}/messages",
        json={"role": "user", "text": "hi", "tool": tool},
        headers=headers,
    )
    assert response.status_code == 201


@pytest.mark.parametrize("attachment_ids", [5, "abc", {"a": 1}, None])
def test_add_message_ignores_a_non_list_attachment_ids(
    client, headers, conversation, attachment_ids
):
    response = client.post(
        f"/api/chat/conversations/{conversation.id}/messages",
        json={"role": "user", "text": "hi", "attachment_ids": attachment_ids},
        headers=headers,
    )
    assert response.status_code == 201
    assert response.get_json()["attachments"] == []


def test_add_message_skips_unowned_attachment_ids(client, headers, conversation):
    response = client.post(
        f"/api/chat/conversations/{conversation.id}/messages",
        json={"role": "user", "text": "hi", "attachment_ids": [MISSING_ID, "garbage"]},
        headers=headers,
    )
    assert response.status_code == 201
    assert response.get_json()["attachments"] == []


# --- connections: unknown service ---------------------------------------
@pytest.mark.parametrize("service", ["dropbox", "GMAIL", "gmail/../admin", "%2e%2e"])
def test_unknown_service_capabilities_is_404(client, headers, service):
    response = client.get(f"/api/connections/{service}/capabilities", headers=headers)
    assert response.status_code == 404


def test_unknown_service_disconnect_is_404(client, headers):
    response = client.post("/api/connections/dropbox/disconnect", headers=headers)
    assert response.status_code == 404


def test_known_service_capabilities_is_200(client, headers):
    response = client.get("/api/connections/gmail/capabilities", headers=headers)
    assert response.status_code == 200
    assert response.get_json()["service"] == "gmail"


# --- auth boundary -------------------------------------------------------
@pytest.mark.parametrize(
    "path",
    [
        "/api/audit/logs",
        "/api/chat/conversations",
        f"/api/chat/conversations/{MISSING_ID}",
        "/api/connections/gmail/capabilities",
    ],
)
def test_edge_case_paths_still_require_auth(client, path):
    """A malformed id must not become an unauthenticated information leak."""
    assert client.get(path).status_code == 401


@pytest.mark.parametrize("header", ["", "Bearer", "Bearer ", "Basic abc", "Bearer not.a.jwt"])
def test_malformed_authorization_header_is_401_not_500(client, header):
    response = client.get("/api/audit/logs", headers={"Authorization": header})
    assert response.status_code == 401
