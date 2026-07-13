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


# --- multi-image conversational memory (read_conversation/stream_conversation) --

def test_read_conversation_sends_multiple_inline_images(tmp_path, monkeypatch):
    p1 = tmp_path / "a.png"
    p1.write_bytes(b"one")
    p2 = tmp_path / "b.jpg"
    p2.write_bytes(b"two")
    captured = {}

    def fake_post(url, params=None, json=None, timeout=None):
        captured["json"] = json
        return _Resp(200, _ok("It was issued by Acme Corp."))

    monkeypatch.setattr(vision.requests, "post", fake_post)
    answer = vision.read_conversation(
        _CFG, [(str(p1), "image/png"), (str(p2), "image/jpeg")], "who issued it?",
        history="User: here's an invoice\nAssistant: got it",
    )
    assert answer == "It was issued by Acme Corp."
    parts = captured["json"]["contents"][0]["parts"]
    inline_parts = [p["inline_data"] for p in parts if "inline_data" in p]
    assert len(inline_parts) == 2
    assert {p["mime_type"] for p in inline_parts} == {"image/png", "image/jpeg"}
    # The history and question must both be present as text parts.
    text_blobs = " ".join(p["text"] for p in parts if "text" in p)
    assert "who issued it?" in text_blobs
    assert "invoice" in text_blobs


def test_read_conversation_skips_unreadable_images_without_failing(tmp_path, monkeypatch):
    p1 = tmp_path / "a.png"
    p1.write_bytes(b"one")
    monkeypatch.setattr(vision.requests, "post",
                        lambda *a, **k: _Resp(200, _ok("Answer using the one good image.")))
    answer = vision.read_conversation(
        _CFG, [("/no/such/file.png", "image/png"), (str(p1), "image/png")], "what is it?",
    )
    assert answer == "Answer using the one good image."


def test_read_conversation_returns_none_when_no_images_decodable():
    assert vision.read_conversation(_CFG, [("/no/such/file.png", "image/png")], "q") is None


def test_stream_conversation_yields_incremental_deltas(tmp_path, monkeypatch):
    p = tmp_path / "a.png"
    p.write_bytes(b"bytes")

    class _StreamResp:
        status_code = 200

        def iter_lines(self, decode_unicode=True):
            yield 'data: {"candidates": [{"content": {"parts": [{"text": "It was "}]}}]}'
            yield ""
            yield 'data: {"candidates": [{"content": {"parts": [{"text": "issued by Acme."}]}}]}'
            yield "data: [DONE]"

    captured = {}

    def fake_post(url, params=None, json=None, timeout=None, stream=None):
        captured["url"] = url
        captured["stream"] = stream
        return _StreamResp()

    monkeypatch.setattr(vision.requests, "post", fake_post)
    deltas = list(vision.stream_conversation(_CFG, [(str(p), "image/png")], "who issued it?"))
    assert deltas == ["It was ", "issued by Acme."]
    assert captured["stream"] is True
    assert "streamGenerateContent" in captured["url"]
