"""Unit tests for the Gemini term-date extractor (US-E8-API-1).

Never calls the real Gemini API — ``term_date_extractor.requests.post`` is
monkeypatched (mirrors test_vision.py / test_attachment_qa.py). The contract
under test: on ANY failure the extractor returns ``None`` and never raises.
"""
from __future__ import annotations

import json

import pytest

from app.automation import term_date_extractor as tde

_CFG = {
    "LLM_ASSIST_ENABLED": True,
    "GEMINI_API_KEY": "k",
    "GEMINI_MODEL": "gemini-2.5-pro",
    "LLM_TIMEOUT_SECONDS": 30,
}
_PDF = b"%PDF-1.4 fake bytes"


class _Resp:
    def __init__(self, text, status=200):
        self._text = text
        self.status_code = status
        self.text = text if isinstance(text, str) else ""

    def json(self):
        return {"candidates": [{"content": {"parts": [{"text": self._text}]}}]}


@pytest.fixture(autouse=True)
def _reset_breaker():
    tde._breaker.reset()
    yield
    tde._breaker.reset()


def _patch_post(monkeypatch, resp_or_exc):
    def fake_post(*a, **k):
        if isinstance(resp_or_exc, Exception):
            raise resp_or_exc
        return resp_or_exc
    monkeypatch.setattr(tde.requests, "post", fake_post)


def test_returns_candidates_on_success(monkeypatch):
    payload = {"candidates": [{"label": "Autumn Term", "start_date": "2026-09-01",
                               "end_date": "2026-10-23"}]}
    _patch_post(monkeypatch, _Resp(json.dumps(payload)))
    out = tde.extract_term_dates(_CFG, _PDF, "application/pdf")
    assert out == payload


def test_empty_candidates_passes_through(monkeypatch):
    _patch_post(monkeypatch, _Resp(json.dumps({"candidates": []})))
    assert tde.extract_term_dates(_CFG, _PDF, "application/pdf") == {"candidates": []}


def test_none_when_feature_disabled(monkeypatch):
    _patch_post(monkeypatch, _Resp(json.dumps({"candidates": []})))
    assert tde.extract_term_dates({"LLM_ASSIST_ENABLED": False, "GEMINI_API_KEY": ""},
                                  _PDF, "application/pdf") is None


def test_none_for_unsupported_mime_without_calling_gemini(monkeypatch):
    called = {"n": 0}
    monkeypatch.setattr(tde.requests, "post", lambda *a, **k: called.__setitem__("n", called["n"] + 1))
    assert tde.extract_term_dates(_CFG, _PDF, "application/msword") is None
    assert tde.extract_term_dates(_CFG, _PDF, "text/plain") is None
    assert called["n"] == 0


def test_none_for_empty_bytes(monkeypatch):
    _patch_post(monkeypatch, _Resp(json.dumps({"candidates": []})))
    assert tde.extract_term_dates(_CFG, b"", "application/pdf") is None


def test_none_on_non_200(monkeypatch):
    _patch_post(monkeypatch, _Resp("server error", status=500))
    assert tde.extract_term_dates(_CFG, _PDF, "application/pdf") is None


def test_none_on_request_exception_timeout(monkeypatch):
    _patch_post(monkeypatch, TimeoutError("timed out"))
    assert tde.extract_term_dates(_CFG, _PDF, "application/pdf") is None


def test_none_on_unparseable_text(monkeypatch):
    _patch_post(monkeypatch, _Resp("this is not json at all"))
    assert tde.extract_term_dates(_CFG, _PDF, "application/pdf") is None


def test_none_when_parsed_is_not_a_dict(monkeypatch):
    _patch_post(monkeypatch, _Resp(json.dumps(["not", "a", "dict"])))
    assert tde.extract_term_dates(_CFG, _PDF, "application/pdf") is None


def test_candidates_coerced_to_list_when_missing(monkeypatch):
    # A dict without a proper "candidates" list still yields a safe shape.
    _patch_post(monkeypatch, _Resp(json.dumps({"foo": "bar"})))
    assert tde.extract_term_dates(_CFG, _PDF, "application/pdf") == {"candidates": []}


def test_jpeg_and_png_are_supported(monkeypatch):
    _patch_post(monkeypatch, _Resp(json.dumps({"candidates": []})))
    assert tde.extract_term_dates(_CFG, b"\xff\xd8fake", "image/jpeg") == {"candidates": []}
    assert tde.extract_term_dates(_CFG, b"\x89PNGfake", "image/png") == {"candidates": []}


def test_mime_with_charset_suffix_is_normalised(monkeypatch):
    _patch_post(monkeypatch, _Resp(json.dumps({"candidates": []})))
    assert tde.extract_term_dates(_CFG, _PDF, "application/pdf; charset=binary") == {"candidates": []}
