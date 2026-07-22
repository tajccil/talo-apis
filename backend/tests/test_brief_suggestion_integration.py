"""Regression cover for the Epic E4 integration point: `GET /api/brief` gains
one additive `topSuggestion` field. Every pre-existing field/behaviour must
be untouched -- this is the highest-risk step for an E3 regression, so it
gets its own explicit before/after checks rather than relying only on
`test_brief_full.py` continuing to pass.
"""
from __future__ import annotations

import pytest

from app.automation import suggestion_engine
from app.automation.suggestion_rules.base import SuggestionRule
from app.brief import full_brief
from app.calendar import calendar_aggregator
from app.integrations.core import permission_policy as pp


def _quiet_brief(monkeypatch):
    """No calendar events, no connected tasks -- a context in which none of
    the real E4-03 rules fire, so `topSuggestion` is expected to be null."""
    monkeypatch.setattr(calendar_aggregator, "get_unified_events", lambda u, s, e: [])
    monkeypatch.setattr(pp, "has_service", lambda user, key: False)


def test_topsuggestion_is_null_by_default_and_envelope_unchanged(client, make_user, auth_headers, monkeypatch):
    """Existing E3 behaviour: every field present, calendar/tasks/etc. exactly
    as before, plus the new field defaulting to null in a quiet context."""
    _quiet_brief(monkeypatch)
    r = client.get("/api/brief", headers=auth_headers(make_user()))
    assert r.status_code == 200
    body = r.get_json()
    assert set(body) == set(full_brief.ENVELOPE_KEYS)
    assert "topSuggestion" in body
    assert body["topSuggestion"] is None
    # Pre-existing E3 fields are completely unaffected.
    assert body["calendar"] == []
    assert isinstance(body["suggestions"], list)
    assert isinstance(body["summary"], str) and body["summary"]


def test_topsuggestion_populated_when_a_rule_fires(client, make_user, auth_headers, monkeypatch):
    _quiet_brief(monkeypatch)

    class _FiresRule(SuggestionRule):
        name = "test_rule"

        def evaluate(self, user, brief_context):
            return self.candidate(user, title="Test suggestion", short_message="Hello.", priority=1)

    monkeypatch.setattr(suggestion_engine, "REGISTERED_RULES", [_FiresRule()])
    r = client.get("/api/brief", headers=auth_headers(make_user()))
    assert r.status_code == 200
    body = r.get_json()
    assert body["topSuggestion"] is not None
    assert body["topSuggestion"]["source"] == "test_rule"
    assert body["topSuggestion"]["status"] == "generated"
    # Everything else is still exactly as before.
    assert set(body) == set(full_brief.ENVELOPE_KEYS)


def test_a_raising_rule_still_yields_a_complete_brief(client, make_user, auth_headers, monkeypatch):
    """A rule blowing up must degrade to `topSuggestion: null` -- never a 5xx,
    never a partial envelope (same guarantee every other section already has)."""
    _quiet_brief(monkeypatch)

    class _BrokenRule(SuggestionRule):
        name = "broken_rule"

        def evaluate(self, user, brief_context):
            raise RuntimeError("boom")

    monkeypatch.setattr(suggestion_engine, "REGISTERED_RULES", [_BrokenRule()])
    r = client.get("/api/brief", headers=auth_headers(make_user()))
    assert r.status_code == 200
    body = r.get_json()
    assert body["topSuggestion"] is None
    assert set(body) == set(full_brief.ENVELOPE_KEYS)


def test_engine_itself_raising_still_yields_a_complete_brief(client, make_user, auth_headers, monkeypatch):
    """Even if the engine call itself raises (not just one rule), the brief's
    own `_guarded` wrapper (the same one every section already uses) must
    still degrade to `topSuggestion: null` rather than a 500."""
    _quiet_brief(monkeypatch)

    def _boom(user, config, brief_context):
        raise RuntimeError("engine exploded")

    monkeypatch.setattr(full_brief, "_run_suggestion_engine", _boom)
    r = client.get("/api/brief", headers=auth_headers(make_user()))
    assert r.status_code == 200
    assert r.get_json()["topSuggestion"] is None


def test_daily_brief_mvp_endpoint_is_untouched(client, make_user, auth_headers, monkeypatch):
    """`/api/brief/daily` (the events-only MVP) never gained topSuggestion or
    any other new field -- Epic E4 only touches the full `/api/brief`."""
    _quiet_brief(monkeypatch)
    r = client.get("/api/brief/daily", headers=auth_headers(make_user()))
    assert r.status_code == 200
    assert "topSuggestion" not in r.get_json()
