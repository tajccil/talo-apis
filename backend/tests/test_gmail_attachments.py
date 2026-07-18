"""Attachment reading: PDF/DOCX/TXT/CSV content, downloaded on demand and read
with Gemini (US: "Read attachments/PDFs/documents" -- deep understanding, not
just subject lines, and "only read attachments when needed")."""
from __future__ import annotations

import base64
import os

import pytest

from app.integrations.core import scope_registry
from app.integrations.core.permission_policy import IntegrationError


class _Exec:
    def __init__(self, data):
        self._data = data

    def execute(self):
        return self._data


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


# ---------------- connector: download + decode ----------------

def test_get_attachment_downloads_and_decodes_to_temp_file(app, make_user, connect_account, monkeypatch):
    from app.integrations.google.gmail_connector import GmailConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    raw = b"%PDF-1.4 fake pdf bytes for testing"

    class Attachments:
        def get(self, **k):
            assert k["messageId"] == "m1" and k["id"] == "a1"
            return _Exec({"data": _b64url(raw)})

    class Messages:
        def attachments(self):
            return Attachments()

    class Svc:
        def users(self):
            class U:
                def messages(_self):
                    return Messages()
            return U()

    monkeypatch.setattr(GmailConnector, "_service", lambda self: Svc())
    result = GmailConnector(user).execute_read_action(
        "get_attachment",
        {"message_id": "m1", "attachment_id": "a1", "filename": "invoice.pdf", "mime_type": "application/pdf"},
    )
    try:
        assert result["content_type"] == "application/pdf"
        assert result["filename"] == "invoice.pdf"
        assert result["size"] == len(raw)
        with open(result["file_path"], "rb") as f:
            assert f.read() == raw
    finally:
        os.remove(result["file_path"])


def test_get_attachment_missing_data_raises(app, make_user, connect_account, monkeypatch):
    from app.integrations.google.gmail_connector import GmailConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))

    class Attachments:
        def get(self, **k):
            return _Exec({})  # no "data" key -- e.g. an odd/empty attachment

    class Messages:
        def attachments(self):
            return Attachments()

    class Svc:
        def users(self):
            class U:
                def messages(_self):
                    return Messages()
            return U()

    monkeypatch.setattr(GmailConnector, "_service", lambda self: Svc())
    with pytest.raises(IntegrationError):
        GmailConnector(user).execute_read_action("get_attachment", {"message_id": "m1", "attachment_id": "a1"})


def test_get_attachment_requires_message_and_attachment_id(app, make_user, connect_account):
    from app.integrations.google.gmail_connector import GmailConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    with pytest.raises(IntegrationError):
        GmailConnector(user).execute_read_action("get_attachment", {"message_id": "m1"})


# ---------------- vision.read_attachment: TXT / CSV / DOCX / PDF ----------------

def _fake_gemini(monkeypatch, module, text, capture=None):
    class Resp:
        status_code = 200

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": text}]}}]}

    def fake_post(url, params=None, json=None, timeout=None):
        if capture is not None:
            capture["body"] = json
        return Resp()

    monkeypatch.setattr(module.requests, "post", fake_post)


def test_read_attachment_txt(app, tmp_path, monkeypatch):
    from app.automation import vision

    _fake_gemini(monkeypatch, vision, "It's a plain text memo about Q3 numbers.")
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-key")
    path = tmp_path / "notes.txt"
    path.write_text("Q3 numbers: 120k revenue, 30k profit.")

    answer = vision.read_attachment(app.config, str(path), "text/plain", "What does this say?")
    assert "Q3" in answer


def test_read_attachment_csv(app, tmp_path, monkeypatch):
    from app.automation import vision

    _fake_gemini(monkeypatch, vision, "The CSV lists three invoices.")
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-key")
    path = tmp_path / "invoices.csv"
    path.write_text("id,amount\n1,100\n2,200\n3,300\n")

    answer = vision.read_attachment(app.config, str(path), "text/csv", "How many invoices are listed?")
    assert "three" in answer.lower()


def test_read_attachment_markdown(app, tmp_path, monkeypatch):
    from app.automation import vision

    _fake_gemini(monkeypatch, vision, "A markdown checklist with two open items.")
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-key")
    path = tmp_path / "todo.md"
    path.write_text("# Todo\n- [ ] Ship report\n- [ ] Send invoice\n")

    answer = vision.read_attachment(app.config, str(path), "text/markdown", "Summarise this.")
    assert "checklist" in answer.lower()


def test_read_attachment_docx_extracts_text_locally_before_asking_gemini(app, tmp_path, monkeypatch):
    docx = pytest.importorskip("docx")
    from app.automation import vision

    path = tmp_path / "contract.docx"
    document = docx.Document()
    document.add_paragraph("This agreement is between Acme Corp and Bob Smith.")
    document.save(str(path))

    captured = {}
    _fake_gemini(monkeypatch, vision, "A contract between Acme Corp and Bob Smith.", capture=captured)
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-key")

    answer = vision.read_attachment(
        app.config, str(path),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "Who is this contract between?",
    )
    assert "Acme Corp" in answer

    text_parts = [p["text"] for p in captured["body"]["contents"][0]["parts"] if "text" in p]
    assert any("Acme Corp and Bob Smith" in t for t in text_parts)
    # It must be the extracted plain text, not inline_data -- Gemini has no
    # inline path for a zipped-XML docx.
    assert not any("inline_data" in p for p in captured["body"]["contents"][0]["parts"])


def test_read_attachment_pdf_sent_as_inline_data_not_text(app, tmp_path, monkeypatch):
    from app.automation import vision

    captured = {}
    _fake_gemini(monkeypatch, vision, "Invoice #A100 for $450, due 2026-07-30.", capture=captured)
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-key")
    path = tmp_path / "invoice.pdf"
    path.write_bytes(b"%PDF-1.4 minimal fake pdf bytes")

    answer = vision.read_attachment(app.config, str(path), "application/pdf", "Summarise this invoice.")
    assert "A100" in answer

    parts = captured["body"]["contents"][0]["parts"]
    assert any(p.get("inline_data", {}).get("mime_type") == "application/pdf" for p in parts)


def test_read_attachment_unsupported_type_returns_none(app, tmp_path, monkeypatch):
    from app.automation import vision

    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-key")
    path = tmp_path / "archive.zip"
    path.write_bytes(b"PK\x03\x04fake zip")
    assert vision.read_attachment(app.config, str(path), "application/zip", "What's in this?") is None


# ---------------- email_flow: body + attachment content combined ----------------

def test_answer_with_content_uses_body_and_attachment_together(app, make_user, connect_account, monkeypatch):
    from app.automation import email_flow, vision
    from app.integrations.google.gmail_connector import GmailConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    monkeypatch.setitem(app.config, "LLM_ASSIST_ENABLED", True)
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-key")

    def fake_execute(self, action, params):
        if action == "read_message":
            return {
                "id": "m1", "from": "boss@acme.com", "date": "Mon, 1 Jul 2026",
                "subject": "Invoice attached", "body": "Please find the invoice attached.",
                "attachments": [{"attachment_id": "a1", "filename": "invoice.pdf", "mime_type": "application/pdf"}],
            }
        assert action == "get_attachment"
        return {"file_path": "/nonexistent/invoice.pdf", "content_type": "application/pdf"}

    monkeypatch.setattr(GmailConnector, "execute_read_action", fake_execute)
    monkeypatch.setattr(vision, "read_attachment",
                        lambda config, path, ctype, question: "Invoice #A100 for $450, due 2026-07-30.")

    captured = {}
    _fake_gemini(monkeypatch, email_flow, "It's invoice #A100 for $450, due July 30.", capture=captured)

    answer = email_flow.answer_with_content(
        app.config, user, "How much is the invoice and when is it due?", "m1",
    )
    assert answer == "It's invoice #A100 for $450, due July 30."

    prompt_text = captured["body"]["contents"][0]["parts"][0]["text"]
    assert "Please find the invoice attached." in prompt_text  # the body
    assert "Invoice #A100 for $450" in prompt_text  # the attachment content


def test_answer_with_content_caps_attachments_read(app, make_user, connect_account, monkeypatch):
    """Reading N attachments costs N downloads + N Gemini calls -- bounded at
    _MAX_ATTACHMENTS_READ, not "read everything the email has"."""
    from app.automation import email_flow, vision
    from app.integrations.google.gmail_connector import GmailConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    monkeypatch.setitem(app.config, "LLM_ASSIST_ENABLED", True)
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-key")

    attachments = [
        {"attachment_id": f"a{i}", "filename": f"f{i}.txt", "mime_type": "text/plain"} for i in range(5)
    ]

    def fake_execute(self, action, params):
        if action == "read_message":
            return {"id": "m1", "from": "x@y.com", "date": "Mon", "subject": "Docs",
                     "body": "See attached.", "attachments": attachments}
        return {"file_path": f"/nonexistent/{params['attachment_id']}.txt", "content_type": "text/plain"}

    monkeypatch.setattr(GmailConnector, "execute_read_action", fake_execute)
    reads = []
    monkeypatch.setattr(vision, "read_attachment",
                        lambda config, path, ctype, question: reads.append(path) or "some text")
    _fake_gemini(monkeypatch, email_flow, "Summary of the attached files.")

    email_flow.answer_with_content(app.config, user, "What do the attachments say?", "m1")
    assert len(reads) == email_flow._MAX_ATTACHMENTS_READ


def test_answer_with_content_skips_one_bad_attachment_not_the_others(app, make_user, connect_account, monkeypatch):
    from app.automation import email_flow, vision
    from app.integrations.google.gmail_connector import GmailConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    monkeypatch.setitem(app.config, "LLM_ASSIST_ENABLED", True)
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-key")

    attachments = [
        {"attachment_id": "bad", "filename": "bad.pdf", "mime_type": "application/pdf"},
        {"attachment_id": "good", "filename": "good.txt", "mime_type": "text/plain"},
    ]

    def fake_execute(self, action, params):
        if action == "read_message":
            return {"id": "m1", "from": "x@y.com", "date": "Mon", "subject": "Docs",
                     "body": "See attached.", "attachments": attachments}
        if params["attachment_id"] == "bad":
            raise RuntimeError("download failed")
        return {"file_path": "/nonexistent/good.txt", "content_type": "text/plain"}

    monkeypatch.setattr(GmailConnector, "execute_read_action", fake_execute)
    monkeypatch.setattr(vision, "read_attachment",
                        lambda config, path, ctype, question: "the good file's content")
    captured = {}
    _fake_gemini(monkeypatch, email_flow, "Based on the readable attachment...", capture=captured)

    answer = email_flow.answer_with_content(app.config, user, "What's in the attachments?", "m1")
    assert answer  # one failure must not sink the whole answer
    prompt_text = captured["body"]["contents"][0]["parts"][0]["text"]
    assert "the good file's content" in prompt_text
