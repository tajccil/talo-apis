"""API + integration tests for the term-dates endpoints (US-E8-API-1).

Covers auth, the extract/confirm contracts, user isolation, validation, edge
cases, and the mandatory "nothing persists before confirm" guarantee. The Gemini
extractor is monkeypatched — the real API is never called (project convention).
"""
from __future__ import annotations

import pytest

from app.automation import term_date_extractor
from app.models.chat_attachment import ChatAttachment
from app.models.family_member import FamilyMember


def _make_member(user, name="Jamie"):
    return FamilyMember(user_id=str(user.id), name=name).save()


def _make_attachment(user, tmp_path, content_type="application/pdf", body=b"%PDF fake"):
    f = tmp_path / "school.pdf"
    f.write_bytes(body)
    return ChatAttachment(
        user_id=str(user.id), filename="school.pdf", file_path=str(f),
        content_type=content_type, size_bytes=len(body),
    ).save()


def _stub_extract(monkeypatch, result):
    monkeypatch.setattr(term_date_extractor, "extract_term_dates", lambda *a, **k: result)


_ONE = {"candidates": [{"label": "Autumn Term", "start_date": "2026-09-01", "end_date": "2026-10-23"}]}


# --------------------------- extract: auth + shape --------------------------- #

def test_extract_requires_auth(client):
    r = client.post("/api/term-dates/extract", json={"attachment_id": "x"})
    assert r.status_code == 401


def test_extract_returns_candidates_and_carries_request_id(
    client, app, make_user, auth_headers, monkeypatch, tmp_path,
):
    user = make_user()
    _make_member(user, "Jamie")
    att = _make_attachment(user, tmp_path)
    _stub_extract(monkeypatch, _ONE)

    r = client.post("/api/term-dates/extract",
                    json={"attachment_id": str(att.id)}, headers=auth_headers(user))
    assert r.status_code == 200
    body = r.get_json()
    assert body["candidates"] == _ONE["candidates"]
    assert body["children"] == [{"id": str(FamilyMember.objects.first().id), "name": "Jamie"}]
    assert body["ambiguous_child"] is False
    assert body["auto_assigned_family_member_id"] == str(FamilyMember.objects.first().id)
    assert r.headers.get("X-Request-Id")


def test_extract_empty_candidates_when_gemini_fails(
    client, make_user, auth_headers, monkeypatch, tmp_path,
):
    user = make_user()
    _make_member(user)
    att = _make_attachment(user, tmp_path)
    _stub_extract(monkeypatch, None)  # extractor failure/timeout -> None

    r = client.post("/api/term-dates/extract",
                    json={"attachment_id": str(att.id)}, headers=auth_headers(user))
    assert r.status_code == 200  # never a 500
    assert r.get_json()["candidates"] == []


def test_extract_auto_assigns_when_one_child(
    client, make_user, auth_headers, monkeypatch, tmp_path,
):
    user = make_user()
    member = _make_member(user, "Solo")
    att = _make_attachment(user, tmp_path)
    _stub_extract(monkeypatch, _ONE)
    body = client.post("/api/term-dates/extract",
                       json={"attachment_id": str(att.id)}, headers=auth_headers(user)).get_json()
    assert body["ambiguous_child"] is False
    assert body["auto_assigned_family_member_id"] == str(member.id)


def test_extract_flags_ambiguous_when_multiple_children(
    client, make_user, auth_headers, monkeypatch, tmp_path,
):
    user = make_user()
    _make_member(user, "Jamie")
    _make_member(user, "Alex")
    att = _make_attachment(user, tmp_path)
    _stub_extract(monkeypatch, _ONE)
    body = client.post("/api/term-dates/extract",
                       json={"attachment_id": str(att.id)}, headers=auth_headers(user)).get_json()
    assert body["ambiguous_child"] is True
    assert body["auto_assigned_family_member_id"] is None
    assert {c["name"] for c in body["children"]} == {"Jamie", "Alex"}


def test_extract_drops_malformed_candidates_never_guesses(
    client, make_user, auth_headers, monkeypatch, tmp_path,
):
    user = make_user()
    _make_member(user)
    att = _make_attachment(user, tmp_path)
    _stub_extract(monkeypatch, {"candidates": [
        {"label": "Autumn Term", "start_date": "2026-09-01", "end_date": "2026-10-23"},  # ok
        {"label": "No dates"},                                                            # missing dates
        {"label": "Bad", "start_date": "not-a-date", "end_date": "2026-10-23"},           # unparseable
        {"label": "Reversed", "start_date": "2026-10-23", "end_date": "2026-09-01"},      # end < start
        {"start_date": "2026-09-01", "end_date": "2026-10-23"},                           # no label
    ]})
    body = client.post("/api/term-dates/extract",
                       json={"attachment_id": str(att.id)}, headers=auth_headers(user)).get_json()
    assert body["candidates"] == _ONE["candidates"]  # only the one valid entry survives


def test_extract_unknown_attachment_is_404(client, make_user, auth_headers, monkeypatch):
    user = make_user()
    _stub_extract(monkeypatch, _ONE)
    r = client.post("/api/term-dates/extract",
                    json={"attachment_id": "64b2f0000000000000000000"}, headers=auth_headers(user))
    assert r.status_code == 404
    assert r.get_json()["error"] == "not_found"


def test_extract_attachment_of_another_user_is_404(
    client, make_user, auth_headers, monkeypatch, tmp_path,
):
    owner = make_user(email="owner@example.com")
    other = make_user(email="other@example.com")
    att = _make_attachment(owner, tmp_path)
    _stub_extract(monkeypatch, _ONE)
    r = client.post("/api/term-dates/extract",
                    json={"attachment_id": str(att.id)}, headers=auth_headers(other))
    assert r.status_code == 404  # never reveals another user's attachment


def test_extract_missing_attachment_id_is_400(client, make_user, auth_headers):
    user = make_user()
    for body in ({}, {"attachment_id": ""}, {"attachment_id": "  "}, {"attachment_id": 5}):
        r = client.post("/api/term-dates/extract", json=body, headers=auth_headers(user))
        assert r.status_code == 400, body
        assert r.get_json()["error"] == "validation_error"


def test_extract_non_json_body_is_400(client, make_user, auth_headers):
    user = make_user()
    r = client.post("/api/term-dates/extract", data="not json",
                    headers={**auth_headers(user), "Content-Type": "text/plain"})
    assert r.status_code == 400


def test_extract_persists_nothing(
    client, make_user, auth_headers, monkeypatch, tmp_path,
):
    """The mandatory confirm step: /extract must never write term_dates."""
    user = make_user()
    member = _make_member(user)
    att = _make_attachment(user, tmp_path)
    _stub_extract(monkeypatch, _ONE)
    client.post("/api/term-dates/extract",
                json={"attachment_id": str(att.id)}, headers=auth_headers(user))
    member.reload()
    assert list(member.term_dates) == []  # nothing saved before /confirm


# ------------------------------- confirm ------------------------------------- #

def test_confirm_requires_auth(client):
    assert client.post("/api/term-dates/confirm", json={}).status_code == 401


def test_confirm_saves_term_dates_to_family_member(client, make_user, auth_headers):
    user = make_user()
    member = _make_member(user)
    r = client.post("/api/term-dates/confirm", headers=auth_headers(user), json={
        "family_member_id": str(member.id),
        "term_dates": [{"label": "Autumn Term", "start_date": "2026-09-01", "end_date": "2026-10-23"}],
    })
    assert r.status_code == 200
    body = r.get_json()
    assert body["family_member_id"] == str(member.id)
    assert body["term_dates"] == [
        {"label": "Autumn Term", "start_date": "2026-09-01", "end_date": "2026-10-23", "source": "chat_upload"}
    ]
    member.reload()
    assert len(member.term_dates) == 1
    assert member.term_dates[0].label == "Autumn Term"
    assert member.term_dates[0].source == "chat_upload"
    assert member.term_dates[0].confirmed_at is not None


def test_confirm_replace_is_idempotent(client, make_user, auth_headers):
    user = make_user()
    member = _make_member(user)
    payload = {"family_member_id": str(member.id),
               "term_dates": [{"label": "Autumn Term", "start_date": "2026-09-01", "end_date": "2026-10-23"}]}
    client.post("/api/term-dates/confirm", headers=auth_headers(user), json=payload)
    client.post("/api/term-dates/confirm", headers=auth_headers(user), json=payload)
    member.reload()
    assert len(member.term_dates) == 1  # replace, not append -> no duplication


def test_confirm_replaces_previous_set(client, make_user, auth_headers):
    user = make_user()
    member = _make_member(user)
    client.post("/api/term-dates/confirm", headers=auth_headers(user), json={
        "family_member_id": str(member.id),
        "term_dates": [{"label": "Autumn Term", "start_date": "2026-09-01", "end_date": "2026-10-23"}]})
    client.post("/api/term-dates/confirm", headers=auth_headers(user), json={
        "family_member_id": str(member.id),
        "term_dates": [{"label": "Spring Term", "start_date": "2027-01-05", "end_date": "2027-03-31"}]})
    member.reload()
    assert [td.label for td in member.term_dates] == ["Spring Term"]


def test_confirm_rejects_member_of_another_user_and_writes_nothing(client, make_user, auth_headers):
    owner = make_user(email="owner@example.com")
    other = make_user(email="other@example.com")
    member = _make_member(owner)
    r = client.post("/api/term-dates/confirm", headers=auth_headers(other), json={
        "family_member_id": str(member.id),
        "term_dates": [{"label": "Autumn Term", "start_date": "2026-09-01", "end_date": "2026-10-23"}]})
    assert r.status_code == 404
    assert r.get_json()["error"] == "not_found"
    member.reload()
    assert list(member.term_dates) == []  # no cross-household write


def test_confirm_unknown_member_is_404(client, make_user, auth_headers):
    user = make_user()
    r = client.post("/api/term-dates/confirm", headers=auth_headers(user), json={
        "family_member_id": "64b2f0000000000000000000", "term_dates": []})
    assert r.status_code == 404


def test_confirm_deleted_member_is_404(client, make_user, auth_headers):
    from app.services import family_member_service
    user = make_user()
    member = _make_member(user)
    family_member_service.soft_delete_member(user, str(member.id))
    r = client.post("/api/term-dates/confirm", headers=auth_headers(user), json={
        "family_member_id": str(member.id),
        "term_dates": [{"label": "Autumn Term", "start_date": "2026-09-01", "end_date": "2026-10-23"}]})
    assert r.status_code == 404


def test_confirm_missing_family_member_id_is_400(client, make_user, auth_headers):
    user = make_user()
    r = client.post("/api/term-dates/confirm", headers=auth_headers(user),
                    json={"term_dates": []})
    assert r.status_code == 400
    assert r.get_json()["error"] == "validation_error"


@pytest.mark.parametrize("term_dates", [
    [],                                                                            # empty list
    "notalist",                                                                    # not a list
    [{"start_date": "2026-09-01", "end_date": "2026-10-23"}],                      # missing label
    [{"label": "", "start_date": "2026-09-01", "end_date": "2026-10-23"}],         # blank label
    [{"label": "T", "start_date": "nope", "end_date": "2026-10-23"}],              # bad start
    [{"label": "T", "start_date": "2026-09-01", "end_date": "2026/10/23"}],        # bad end format
    [{"label": "T", "start_date": "2026-10-23", "end_date": "2026-09-01"}],        # end before start
    [{"label": "T", "start_date": "2026-09-01"}],                                  # missing end
    ["notanobject"],                                                              # not an object
])
def test_confirm_validation_rejects_bad_term_dates(client, make_user, auth_headers, term_dates):
    user = make_user()
    member = _make_member(user)
    r = client.post("/api/term-dates/confirm", headers=auth_headers(user), json={
        "family_member_id": str(member.id), "term_dates": term_dates})
    assert r.status_code == 400, term_dates
    assert r.get_json()["error"] == "validation_error"
    member.reload()
    assert list(member.term_dates) == []  # invalid confirm never persists


def test_confirm_accepts_multiple_ranges(client, make_user, auth_headers):
    user = make_user()
    member = _make_member(user)
    r = client.post("/api/term-dates/confirm", headers=auth_headers(user), json={
        "family_member_id": str(member.id),
        "term_dates": [
            {"label": "Autumn Term", "start_date": "2026-09-01", "end_date": "2026-10-23"},
            {"label": "Christmas Holidays", "start_date": "2026-12-19", "end_date": "2027-01-04"},
        ]})
    assert r.status_code == 200
    member.reload()
    assert [td.label for td in member.term_dates] == ["Autumn Term", "Christmas Holidays"]
