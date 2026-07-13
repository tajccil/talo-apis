"""Reading an uploaded image/PDF via Gemini's multimodal model (HTTP mocked)."""
from __future__ import annotations

from app.automation import vision


class _Resp:
    def __init__(self, status, payload=None, text=""):
        self.status_code = status
        self._payload = payload or {}
        self.text = text

    def json(self):
        return self._payload


def _ok(text):
    return {"candidates": [{"content": {"parts": [{"text": text}]}}]}


_CFG = {"LLM_ASSIST_ENABLED": True, "GEMINI_API_KEY": "k", "GEMINI_MODEL": "gemini-2.5-pro"}


def test_read_attachment_returns_answer(tmp_path, monkeypatch):
    p = tmp_path / "pic.png"
    p.write_bytes(b"\x89PNG\r\n\x1a\n fake image bytes")
    monkeypatch.setattr(vision.requests, "post",
                        lambda *a, **k: _Resp(200, _ok("A golden retriever on a beach.")))
    assert vision.read_attachment(_CFG, str(p), "image/png", "what is this") \
        == "A golden retriever on a beach."


def test_read_attachment_sends_the_file_inline(tmp_path, monkeypatch):
    p = tmp_path / "pic.png"
    p.write_bytes(b"hello-bytes")
    captured = {}

    def fake_post(url, params=None, json=None, timeout=None):
        captured["json"] = json
        return _Resp(200, _ok("ok"))

    monkeypatch.setattr(vision.requests, "post", fake_post)
    vision.read_attachment(_CFG, str(p), "image/png", "q")
    parts = captured["json"]["contents"][0]["parts"]
    inline = next(part["inline_data"] for part in parts if "inline_data" in part)
    assert inline["mime_type"] == "image/png"
    assert inline["data"]  # base64 of the file bytes


def test_read_attachment_http_error_returns_none(tmp_path, monkeypatch):
    p = tmp_path / "pic.png"
    p.write_bytes(b"data")
    monkeypatch.setattr(vision.requests, "post", lambda *a, **k: _Resp(500, text="server error"))
    assert vision.read_attachment(_CFG, str(p), "image/png", "q") is None


def test_read_pdf_is_supported(tmp_path, monkeypatch):
    p = tmp_path / "doc.pdf"
    p.write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setattr(vision.requests, "post", lambda *a, **k: _Resp(200, _ok("A one-page invoice.")))
    assert vision.read_attachment(_CFG, str(p), "application/pdf", "summarise") == "A one-page invoice."


def test_unsupported_type_returns_none(tmp_path):
    p = tmp_path / "note.txt"
    p.write_bytes(b"data")
    assert vision.read_attachment(_CFG, str(p), "text/plain", "q") is None


def test_missing_file_returns_none():
    assert vision.read_attachment(_CFG, "/no/such/file.png", "image/png", "q") is None


def test_is_enabled_needs_key_and_flag():
    assert vision.is_enabled({"LLM_ASSIST_ENABLED": True, "GEMINI_API_KEY": "k"}) is True
    assert vision.is_enabled({"LLM_ASSIST_ENABLED": True, "GEMINI_API_KEY": ""}) is False
    assert vision.is_enabled({"LLM_ASSIST_ENABLED": False, "GEMINI_API_KEY": "k"}) is False
