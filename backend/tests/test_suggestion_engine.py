"""Tests for the suggestion engine + rule-plugin framework (US-E4-API-2).

No real rules exist yet (those land in US-E4-API-3) -- these tests use mock
rules registered temporarily via monkeypatch, per the epic's own test plan.
"""
from __future__ import annotations

import pytest

from app.automation import suggestion_engine
from app.automation.suggestion_rules.base import SuggestionRule
from app.models.suggestion import STATUS_GENERATED, Suggestion


class _MockRule(SuggestionRule):
    def __init__(self, name, fires=True, priority=0, raises=False):
        self.name = name
        self._fires = fires
        self._priority = priority
        self._raises = raises

    def evaluate(self, user, brief_context):
        if self._raises:
            raise RuntimeError("boom")
        if not self._fires:
            return None
        return self.candidate(user, title=f"{self.name} fired", priority=self._priority)


@pytest.fixture()
def user(make_user):
    return make_user(email="parent@example.com")


def _rules(monkeypatch, *rules):
    monkeypatch.setattr(suggestion_engine, "REGISTERED_RULES", list(rules))


def test_engine_returns_none_when_no_rules_fire(monkeypatch, user):
    _rules(monkeypatch, _MockRule("a", fires=False), _MockRule("b", fires=False))
    assert suggestion_engine.run_suggestion_engine(user, {}, {}) is None
    assert Suggestion.objects(user_id=str(user.id)).count() == 0


def test_engine_returns_one_suggestion_when_one_rule_fires(monkeypatch, user):
    _rules(monkeypatch, _MockRule("only_one", fires=True))
    result = suggestion_engine.run_suggestion_engine(user, {}, {})
    assert result is not None
    assert result.source == "only_one"
    assert Suggestion.objects(user_id=str(user.id)).count() == 1


def test_engine_picks_exactly_one_when_multiple_rules_fire(monkeypatch, user):
    _rules(
        monkeypatch,
        _MockRule("low", fires=True, priority=1),
        _MockRule("high", fires=True, priority=9),
        _MockRule("mid", fires=True, priority=5),
    )
    result = suggestion_engine.run_suggestion_engine(user, {}, {})
    assert result.source == "high"  # placeholder ranking: highest priority wins
    assert Suggestion.objects(user_id=str(user.id)).count() == 1


def test_engine_saves_suggestion_with_generated_status(monkeypatch, user):
    _rules(monkeypatch, _MockRule("a", fires=True))
    result = suggestion_engine.run_suggestion_engine(user, {}, {})
    assert result.status == STATUS_GENERATED
    saved = Suggestion.objects(id=result.id).first()
    assert saved.status == STATUS_GENERATED


def test_engine_refresh_does_not_duplicate_active(monkeypatch, user):
    from app.models.suggestion import ACTIVE_STATUSES

    _rules(monkeypatch, _MockRule("only_one", fires=True, priority=1))
    first = suggestion_engine.run_suggestion_engine(user, {}, {})
    second = suggestion_engine.run_suggestion_engine(user, {}, {})
    assert first is not None and second is not None
    assert first.id == second.id
    active = Suggestion.objects(user_id=str(user.id), status__in=list(ACTIVE_STATUSES))
    assert active.count() == 1


def test_engine_refresh_expires_other_active_sources(monkeypatch, user):
    from app.models.suggestion import ACTIVE_STATUSES, STATUS_EXPIRED

    _rules(monkeypatch, _MockRule("alpha", fires=True, priority=1))
    first = suggestion_engine.run_suggestion_engine(user, {}, {})
    _rules(monkeypatch, _MockRule("beta", fires=True, priority=9))
    second = suggestion_engine.run_suggestion_engine(user, {}, {})
    assert second.source == "beta"
    assert first.id != second.id
    first.reload()
    assert first.status == STATUS_EXPIRED
    assert Suggestion.objects(user_id=str(user.id), status__in=list(ACTIVE_STATUSES)).count() == 1


def test_one_raising_rule_does_not_stop_the_others(monkeypatch, user):
    _rules(
        monkeypatch,
        _MockRule("broken", raises=True),
        _MockRule("fine", fires=True, priority=1),
    )
    result = suggestion_engine.run_suggestion_engine(user, {}, {})
    assert result.source == "fine"


def test_all_rules_raising_returns_none(monkeypatch, user):
    _rules(monkeypatch, _MockRule("a", raises=True), _MockRule("b", raises=True))
    assert suggestion_engine.run_suggestion_engine(user, {}, {}) is None


# --- US-E4-API-5: inert future-source stubs --------------------------------

def test_stub_rules_never_fire(monkeypatch, user):
    """With only the real stub plugins registered, the engine returns None."""
    from app.automation.suggestion_rules.chat_stub import ChatStubRule
    from app.automation.suggestion_rules.groups_stub import GroupsStubRule
    from app.automation.suggestion_rules.keep_stub import KeepStubRule
    from app.automation.suggestion_rules.news_stub import NewsStubRule
    from app.automation.suggestion_rules.travel_stub import TravelStubRule

    stubs = [ChatStubRule(), GroupsStubRule(), NewsStubRule(), KeepStubRule(), TravelStubRule()]
    for stub in stubs:
        assert stub.evaluate(user, {"anything": "goes here"}) is None
    _rules(monkeypatch, *stubs)
    assert suggestion_engine.run_suggestion_engine(user, {}, {}) is None


def test_stub_rules_coexist_with_real_rules_without_interference(monkeypatch, user):
    """A firing real rule's candidate still surfaces correctly even with all
    five inert stubs also registered -- proves the engine handles an
    arbitrary number of registered rules without special-casing."""
    from app.automation.suggestion_rules.chat_stub import ChatStubRule
    from app.automation.suggestion_rules.groups_stub import GroupsStubRule
    from app.automation.suggestion_rules.keep_stub import KeepStubRule
    from app.automation.suggestion_rules.news_stub import NewsStubRule
    from app.automation.suggestion_rules.travel_stub import TravelStubRule

    _rules(
        monkeypatch,
        ChatStubRule(), GroupsStubRule(), NewsStubRule(), KeepStubRule(), TravelStubRule(),
        _MockRule("real_rule", fires=True, priority=1),
    )
    result = suggestion_engine.run_suggestion_engine(user, {}, {})
    assert result is not None
    assert result.source == "real_rule"
