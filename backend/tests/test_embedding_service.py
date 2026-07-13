"""embedding_service: Gemini embedContent/batchEmbedContents (HTTP mocked)."""
from __future__ import annotations

from app.services import embedding_service


class _Resp:
    def __init__(self, status, payload=None, text=""):
        self.status_code = status
        self._payload = payload or {}
        self.text = text

    def json(self):
        return self._payload


_CFG = {"MEMORY_RETRIEVAL_ENABLED": True, "GEMINI_API_KEY": "k", "EMBEDDING_MODEL": "text-embedding-004"}


def test_embed_text_returns_vector(monkeypatch):
    monkeypatch.setattr(embedding_service.requests, "post",
                        lambda *a, **k: _Resp(200, {"embedding": {"values": [0.1, 0.2, 0.3]}}))
    assert embedding_service.embed_text(_CFG, "hello") == [0.1, 0.2, 0.3]


def test_embed_text_sends_correct_task_type(monkeypatch):
    captured = {}

    def fake_post(url, params=None, json=None, timeout=None):
        captured["json"] = json
        return _Resp(200, {"embedding": {"values": [0.0]}})

    monkeypatch.setattr(embedding_service.requests, "post", fake_post)
    embedding_service.embed_text(_CFG, "who issued it?", task_type=embedding_service.TASK_RETRIEVAL_QUERY)
    assert captured["json"]["taskType"] == "RETRIEVAL_QUERY"


def test_embed_text_empty_string_returns_none():
    assert embedding_service.embed_text(_CFG, "   ") is None


def test_embed_text_http_error_returns_none(monkeypatch):
    monkeypatch.setattr(embedding_service.requests, "post", lambda *a, **k: _Resp(500, text="err"))
    assert embedding_service.embed_text(_CFG, "hello") is None


def test_embed_text_network_failure_returns_none(monkeypatch):
    def raise_err(*a, **k):
        raise ConnectionError("boom")

    monkeypatch.setattr(embedding_service.requests, "post", raise_err)
    assert embedding_service.embed_text(_CFG, "hello") is None


def test_embed_texts_batch_returns_matching_length(monkeypatch):
    monkeypatch.setattr(
        embedding_service.requests, "post",
        lambda *a, **k: _Resp(200, {"embeddings": [{"values": [0.1]}, {"values": [0.2]}]}),
    )
    result = embedding_service.embed_texts(_CFG, ["a", "b"])
    assert result == [[0.1], [0.2]]


def test_embed_texts_empty_list_returns_empty():
    assert embedding_service.embed_texts(_CFG, []) == []


def test_embed_texts_failure_returns_all_none(monkeypatch):
    monkeypatch.setattr(embedding_service.requests, "post", lambda *a, **k: _Resp(500))
    result = embedding_service.embed_texts(_CFG, ["a", "b"])
    assert result == [None, None]


def test_is_enabled_needs_flag_and_key():
    assert embedding_service.is_enabled({"MEMORY_RETRIEVAL_ENABLED": True, "GEMINI_API_KEY": "k"}) is True
    assert embedding_service.is_enabled({"MEMORY_RETRIEVAL_ENABLED": True, "GEMINI_API_KEY": ""}) is False
    assert embedding_service.is_enabled({"MEMORY_RETRIEVAL_ENABLED": False, "GEMINI_API_KEY": "k"}) is False
