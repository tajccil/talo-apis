"""Chat attachments endpoint (US-E0-API-2).

Upload/storage only: a valid file is stored and a ChatAttachment row is created
with status "queued". Extraction (US-E8-API-1) is out of scope here.
"""
import io
import os

from app.models.chat_attachment import ChatAttachment


def _upload(client, headers=None, *, data=b"%PDF-1.4 test", filename="term.pdf",
            content_type="application/pdf"):
    return client.post(
        "/api/chat/attachments",
        data={"file": (io.BytesIO(data), filename, content_type)},
        headers=headers or {},
        content_type="multipart/form-data",
    )


def test_attachment_upload_requires_auth(client):
    r = _upload(client)  # no Authorization header
    assert r.status_code == 401
    assert ChatAttachment.objects().count() == 0


def test_attachment_upload_accepts_pdf(client, app, make_user, auth_headers, tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, "CHAT_UPLOAD_DIR", str(tmp_path))
    headers = auth_headers(make_user())

    r = _upload(client, headers)
    assert r.status_code == 200
    body = r.get_json()
    assert body["status"] == "queued"
    assert body["attachment_id"]
    assert body["content_type"] == "application/pdf"

    row = ChatAttachment.objects(id=body["attachment_id"]).first()
    assert row is not None
    assert row.status == "queued"
    # The file was actually written to the configured upload dir.
    assert row.file_path.startswith(str(tmp_path))


def test_attachment_upload_accepts_image(client, app, make_user, auth_headers, tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, "CHAT_UPLOAD_DIR", str(tmp_path))
    headers = auth_headers(make_user())
    r = _upload(client, headers, data=b"\x89PNG\r\n\x1a\n", filename="dates.png",
                content_type="image/png")
    assert r.status_code == 200
    assert r.get_json()["content_type"] == "image/png"


def test_attachment_upload_rejects_bad_type(client, app, make_user, auth_headers, tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, "CHAT_UPLOAD_DIR", str(tmp_path))
    headers = auth_headers(make_user())
    r = _upload(client, headers, data=b"MZ\x90\x00", filename="evil.exe",
                content_type="application/x-msdownload")
    assert r.status_code == 400
    assert r.get_json()["error"] == "unsupported_file_type"
    assert ChatAttachment.objects().count() == 0


def test_attachment_upload_rejects_content_mime_mismatch(client, app, make_user, auth_headers, tmp_path, monkeypatch):
    """A file whose bytes don't match its declared type (e.g. an executable
    renamed to .pdf with a spoofed application/pdf header) is rejected by the
    content sniff, and nothing is stored."""
    monkeypatch.setitem(app.config, "CHAT_UPLOAD_DIR", str(tmp_path))
    headers = auth_headers(make_user())
    r = _upload(client, headers, data=b"MZ\x90\x00 this is really an exe",
                filename="fake.pdf", content_type="application/pdf")
    assert r.status_code == 400
    assert r.get_json()["error"] == "unsupported_file_type"
    assert ChatAttachment.objects().count() == 0


def test_attachment_upload_rejects_oversized_file(client, app, make_user, auth_headers, tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, "CHAT_UPLOAD_DIR", str(tmp_path))
    monkeypatch.setitem(app.config, "CHAT_ATTACHMENT_MAX_BYTES", 10)  # 10-byte cap for the test
    headers = auth_headers(make_user())
    r = _upload(client, headers, data=b"x" * 4096)  # 4KB > 10 bytes
    assert r.status_code == 413
    assert r.get_json()["error"] == "file_too_large"
    assert ChatAttachment.objects().count() == 0


# --- listing a conversation's attachments (restore chips after reload/restart) ---

def _create_conversation(client, headers):
    r = client.post("/api/chat/conversations", json={"title": "Automation"}, headers=headers)
    assert r.status_code == 201
    return r.get_json()["conversation_id"]


def _upload_to(client, headers, cid, *, data=b"\x89PNG\r\n\x1a\n", filename="pic.png",
               content_type="image/png"):
    return client.post(
        "/api/chat/attachments",
        data={"file": (io.BytesIO(data), filename, content_type), "conversation_id": cid},
        headers=headers,
        content_type="multipart/form-data",
    )


def test_list_conversation_attachments_returns_unlinked_newest_first(
    client, app, make_user, auth_headers, tmp_path, monkeypatch
):
    monkeypatch.setitem(app.config, "CHAT_UPLOAD_DIR", str(tmp_path))
    headers = auth_headers(make_user())
    cid = _create_conversation(client, headers)
    # Uploaded with no message link — exactly how the automation composer does it.
    id1 = _upload_to(client, headers, cid, filename="first.png").get_json()["attachment_id"]
    id2 = _upload_to(client, headers, cid, filename="second.png").get_json()["attachment_id"]

    r = client.get(f"/api/chat/conversations/{cid}/attachments", headers=headers)
    assert r.status_code == 200
    atts = r.get_json()["attachments"]
    assert [a["attachment_id"] for a in atts] == [id2, id1]  # newest-first
    assert {a["filename"] for a in atts} == {"first.png", "second.png"}


def test_list_conversation_attachments_owner_only(
    client, app, make_user, auth_headers, tmp_path, monkeypatch
):
    monkeypatch.setitem(app.config, "CHAT_UPLOAD_DIR", str(tmp_path))
    owner = auth_headers(make_user(email="owner@example.com"))
    cid = _create_conversation(client, owner)
    _upload_to(client, owner, cid)
    other = auth_headers(make_user(email="other@example.com"))  # a different user
    r = client.get(f"/api/chat/conversations/{cid}/attachments", headers=other)
    assert r.status_code == 404


def test_list_conversation_attachments_requires_auth(
    client, app, make_user, auth_headers, tmp_path, monkeypatch
):
    monkeypatch.setitem(app.config, "CHAT_UPLOAD_DIR", str(tmp_path))
    headers = auth_headers(make_user())
    cid = _create_conversation(client, headers)
    r = client.get(f"/api/chat/conversations/{cid}/attachments")  # no auth
    assert r.status_code == 401


# --- deleting an attachment (true remove: row + file) --------------------

def test_delete_attachment_removes_row_and_file(
    client, app, make_user, auth_headers, tmp_path, monkeypatch
):
    monkeypatch.setitem(app.config, "CHAT_UPLOAD_DIR", str(tmp_path))
    headers = auth_headers(make_user())
    aid = _upload(client, headers).get_json()["attachment_id"]
    path = ChatAttachment.objects(id=aid).first().file_path
    assert os.path.exists(path)

    r = client.delete(f"/api/chat/attachments/{aid}", headers=headers)
    assert r.status_code == 200
    assert r.get_json()["deleted"] is True
    assert ChatAttachment.objects(id=aid).first() is None
    assert not os.path.exists(path)  # file cleaned up too


def test_delete_attachment_owner_only(client, app, make_user, auth_headers, tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, "CHAT_UPLOAD_DIR", str(tmp_path))
    owner = auth_headers(make_user(email="owner@example.com"))
    aid = _upload(client, owner).get_json()["attachment_id"]
    other = auth_headers(make_user(email="other@example.com"))
    r = client.delete(f"/api/chat/attachments/{aid}", headers=other)
    assert r.status_code == 404
    assert ChatAttachment.objects(id=aid).first() is not None  # untouched


def test_delete_attachment_missing_is_404(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    r = client.delete("/api/chat/attachments/000000000000000000000000", headers=headers)
    assert r.status_code == 404
