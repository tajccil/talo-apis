"""memory_extractor: candidate extraction from one exchange (HTTP mocked)."""
from __future__ import annotations

from app.automation import memory_extractor


class _Resp:
    def __init__(self, status, payload=None, text=""):
        self.status_code = status
        self._payload = payload or {}
        self.text = text

    def json(self):
        return self._payload


def _ok(obj):
    import json
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(obj)}]}}]}


_CFG = {"MEMORY_RETRIEVAL_ENABLED": True, "GEMINI_API_KEY": "k", "GEMINI_MODEL": "gemini-2.5-pro"}
_DISABLED_CFG = {"MEMORY_RETRIEVAL_ENABLED": False, "GEMINI_API_KEY": "k"}


def test_extract_candidates_parses_new_fact(monkeypatch):
    monkeypatch.setattr(
        memory_extractor.requests, "post",
        lambda *a, **k: _Resp(200, _ok({"candidates": [
            {"category": "preferred_language", "content": "TypeScript", "confidence_score": 0.9, "action": "new"},
        ]})),
    )
    candidates = memory_extractor.extract_candidates(_CFG, "I prefer TypeScript", "Noted!", [])
    assert candidates == [
        {"category": "preferred_language", "content": "TypeScript", "confidence_score": 0.9, "action": "new"},
    ]


def test_extract_candidates_includes_existing_memories_in_prompt(monkeypatch):
    captured = {}

    def fake_post(url, params=None, json=None, timeout=None):
        captured["json"] = json
        return _Resp(200, _ok({"candidates": []}))

    monkeypatch.setattr(memory_extractor.requests, "post", fake_post)
    memory_extractor.extract_candidates(
        _CFG, "actually I use Rust now", "Got it", [{"memory_id": "abc123", "category": "preferred_language", "content": "Python"}],
    )
    prompt_text = captured["json"]["contents"][0]["parts"][0]["text"]
    assert "abc123" in prompt_text
    assert "Python" in prompt_text


def test_extract_candidates_returns_none_when_disabled():
    assert memory_extractor.extract_candidates(_DISABLED_CFG, "hi", "hello", []) is None


def test_extract_candidates_http_error_returns_none(monkeypatch):
    monkeypatch.setattr(memory_extractor.requests, "post", lambda *a, **k: _Resp(500, text="err"))
    assert memory_extractor.extract_candidates(_CFG, "hi", "hello", []) is None


def test_extract_candidates_malformed_json_returns_none(monkeypatch):
    monkeypatch.setattr(
        memory_extractor.requests, "post",
        lambda *a, **k: _Resp(200, {"candidates": [{"content": {"parts": [{"text": "not json"}]}}]}),
    )
    assert memory_extractor.extract_candidates(_CFG, "hi", "hello", []) is None


def test_extract_candidates_empty_list_when_nothing_durable(monkeypatch):
    monkeypatch.setattr(memory_extractor.requests, "post", lambda *a, **k: _Resp(200, _ok({"candidates": []})))
    assert memory_extractor.extract_candidates(_CFG, "what's the weather", "It's sunny", []) == []
