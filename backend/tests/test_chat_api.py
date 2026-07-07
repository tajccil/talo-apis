"""Chat attachments endpoint (US-E0-API-2).

Upload/storage only: a valid file is stored and a ChatAttachment row is created
with status "queued". Extraction (US-E8-API-1) is out of scope here.
"""
import io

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


def test_attachment_upload_rejects_oversized_file(client, app, make_user, auth_headers, tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, "CHAT_UPLOAD_DIR", str(tmp_path))
    monkeypatch.setitem(app.config, "CHAT_ATTACHMENT_MAX_BYTES", 10)  # 10-byte cap for the test
    headers = auth_headers(make_user())
    r = _upload(client, headers, data=b"x" * 4096)  # 4KB > 10 bytes
    assert r.status_code == 413
    assert r.get_json()["error"] == "file_too_large"
    assert ChatAttachment.objects().count() == 0
