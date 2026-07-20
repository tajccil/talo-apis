"""Tests for AI ranking + copy personalisation (US-E4-API-4). Gemini is
always mocked -- no live API calls in tests.
"""
from __future__ import annotations

import pytest

from app.automation import suggestion_ai
from app.models.suggestion import Suggestion


@pytest.fixture()
def user(make_user):
    return make_user(email="parent@example.com")


def _candidate(source, title, priority=0):
    return Suggestion(user_id="u1", source=source, title=title, priority=priority)


def _enabled_config():
    return {"LLM_ASSIST_ENABLED": True, "GEMINI_API_KEY": "test-key"}


def _fake_response(monkeypatch, text, status_code=200):
    class R:
        def __init__(self):
            self.status_code = status_code
            self.text = text

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": text}]}}]}

    monkeypatch.setattr(suggestion_ai.requests, "post", lambda *a, **k: R())


def test_rank_and_personalize_returns_none_for_empty_candidates(user):
    assert suggestion_ai.rank_and_personalize(_enabled_config(), user, []) is None


def test_rank_and_personalize_returns_none_when_disabled(user):
    candidates = [_candidate("a", "A", 1)]
    assert suggestion_ai.rank_and_personalize({}, user, candidates) is None


def test_rank_and_personalize_picks_top_candidate_and_fills_copy(monkeypatch, user):
    import json
    candidates = [_candidate("a", "A", 1), _candidate("b", "B", 9)]
    _fake_response(monkeypatch, json.dumps({
        "source": "b", "short_message": "Do B now.", "reason": "B matters because...",
    }))
    winner = suggestion_ai.rank_and_personalize(_enabled_config(), user, candidates)
    assert winner is not None
    assert winner.source == "b"
    assert winner.short_message == "Do B now."
    assert winner.reason == "B matters because..."


def test_rank_and_personalize_falls_back_on_gemini_timeout(monkeypatch, user):
    def _raise(*a, **k):
        raise TimeoutError("timed out")

    monkeypatch.setattr(suggestion_ai.requests, "post", _raise)
    candidates = [_candidate("a", "A", 1)]
    assert suggestion_ai.rank_and_personalize(_enabled_config(), user, candidates) is None


def test_rank_and_personalize_falls_back_on_malformed_gemini_response(monkeypatch, user):
    _fake_response(monkeypatch, "not json at all")
    candidates = [_candidate("a", "A", 1)]
    assert suggestion_ai.rank_and_personalize(_enabled_config(), user, candidates) is None


def test_rank_and_personalize_falls_back_on_http_error(monkeypatch, user):
    _fake_response(monkeypatch, "{}", status_code=500)
    candidates = [_candidate("a", "A", 1)]
    assert suggestion_ai.rank_and_personalize(_enabled_config(), user, candidates) is None


def test_rank_and_personalize_falls_back_on_unrecognised_source(monkeypatch, user):
    import json
    _fake_response(monkeypatch, json.dumps({"source": "not_a_real_candidate", "short_message": "x", "reason": "y"}))
    candidates = [_candidate("a", "A", 1)]
    assert suggestion_ai.rank_and_personalize(_enabled_config(), user, candidates) is None


def test_engine_falls_back_to_placeholder_when_ai_disabled(monkeypatch, user):
    """End-to-end: with AI disabled, the engine still produces a winner via
    the placeholder ranking -- a suggestion is never lost to an AI outage."""
    from app.automation import suggestion_engine
    from app.automation.suggestion_rules.base import SuggestionRule

    class _Rule(SuggestionRule):
        def __init__(self, name, priority):
            self.name = name
            self._priority = priority

        def evaluate(self, user, brief_context):
            return self.candidate(user, title=self.name, priority=self._priority)

    monkeypatch.setattr(suggestion_engine, "REGISTERED_RULES", [_Rule("low", 1), _Rule("high", 9)])
    result = suggestion_engine.run_suggestion_engine(user, {}, {})  # AI disabled: empty config
    assert result.source == "high"
    assert result.reason is None  # placeholder path never fills AI copy
