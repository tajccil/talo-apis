"""Unit tests for the meeting-invite confirmation state machine (US: "always
confirm a resolved attendee address once, even a single exact match; a
multi-candidate match gets a numbered list, never a silent guess")."""
from __future__ import annotations

from app.automation import attendee_resolution as ar


def test_resolve_hint_needs_email_when_no_candidates(monkeypatch):
    monkeypatch.setattr(
        "app.automation.attendee_resolution.resolve_person_candidates",
        lambda user, hint, **kwargs: [],
    )
    assert ar.resolve_hint(object(), "Zzyzx") == {"status": ar.NEEDS_EMAIL}


def test_resolve_hint_opts_into_contacts(monkeypatch):
    """Attendee resolution must search Contacts (Google + Outlook), not just
    mail history -- so it passes include_contacts=True through to the cascade."""
    seen = {}

    def fake(user, hint, **kwargs):
        seen.update(kwargs)
        return []

    monkeypatch.setattr("app.automation.attendee_resolution.resolve_person_candidates", fake)
    ar.resolve_hint(object(), "Taj")
    assert seen.get("include_contacts") is True


def test_resolve_hint_single_candidate_needs_confirm(monkeypatch):
    monkeypatch.setattr(
        "app.automation.attendee_resolution.resolve_person_candidates",
        lambda user, hint, **kwargs: [{"name": "Shaik Tajuddin", "emails": ["taj.shaik@cortexcraft.ai"]}],
    )
    result = ar.resolve_hint(object(), "Taj")
    assert result == {
        "status": ar.NEEDS_CONFIRM,
        "candidates": [{"name": "Shaik Tajuddin", "email": "taj.shaik@cortexcraft.ai"}],
    }


def test_resolve_hint_flattens_one_row_per_email_address():
    """A Person can carry more than one address -- the user picks a specific
    one, so numbering must be per-address, not per-person."""
    rows = ar._flatten([{"name": "Shaik Tajuddin", "emails": ["a@x.com", "b@x.com"]}])
    assert rows == [
        {"name": "Shaik Tajuddin", "email": "a@x.com"},
        {"name": "Shaik Tajuddin", "email": "b@x.com"},
    ]


def test_resolve_hint_dedupes_the_same_address_across_candidates():
    rows = ar._flatten([
        {"name": "A", "emails": ["same@x.com"]},
        {"name": "B", "emails": ["same@x.com", "other@x.com"]},
    ])
    assert rows == [
        {"name": "A", "email": "same@x.com"},
        {"name": "B", "email": "other@x.com"},
    ]


def test_build_prompt_single_candidate():
    prompt = ar.build_prompt("Taj", [{"name": "Shaik Tajuddin", "email": "taj@x.com"}])
    assert prompt == 'I found Shaik Tajuddin — taj@x.com for "Taj" — is this who you meant? (yes/no)'


def test_build_prompt_single_candidate_no_name_falls_back_to_email():
    prompt = ar.build_prompt("Taj", [{"name": None, "email": "taj@x.com"}])
    assert prompt == 'I found taj@x.com for "Taj" — is this who you meant? (yes/no)'


def test_build_prompt_multiple_candidates_numbered():
    """Each candidate is shown as "Name — email" so the user can tell people
    apart (per the "show only the matching candidates as name + address"
    requirement); falls back to the bare address when no name is known."""
    prompt = ar.build_prompt("Taj", [
        {"name": "Shaik Tajuddin", "email": "taj@x.com"},
        {"name": "Taj Events", "email": "events@x.com"},
    ])
    assert "1. Shaik Tajuddin — taj@x.com" in prompt
    assert "2. Taj Events — events@x.com" in prompt
    assert "number" in prompt.lower()


def test_interpret_reply_typed_email_always_wins():
    pending = {"candidates": [{"name": "A", "email": "a@x.com"}]}
    assert ar.interpret_reply("actually use bob@other.com", pending) == {
        "action": "typed_email", "email": "bob@other.com",
    }


def test_interpret_reply_single_candidate_yes_confirms():
    pending = {"candidates": [{"name": "A", "email": "a@x.com"}]}
    for reply in ("yes", "Yes", "yep", "correct", "that's him"):
        assert ar.interpret_reply(reply, pending) == {"action": "confirm", "email": "a@x.com"}, reply


def test_interpret_reply_single_candidate_no_rejects():
    pending = {"candidates": [{"name": "A", "email": "a@x.com"}]}
    assert ar.interpret_reply("no", pending) == {"action": "reject", "email": None}


def test_interpret_reply_single_candidate_unclear_reply():
    pending = {"candidates": [{"name": "A", "email": "a@x.com"}]}
    assert ar.interpret_reply("what do you mean", pending) == {"action": "unclear", "email": None}


def test_interpret_reply_multi_candidate_selects_by_number():
    pending = {"candidates": [
        {"name": "A", "email": "a@x.com"},
        {"name": "B", "email": "b@x.com"},
    ]}
    assert ar.interpret_reply("2", pending) == {"action": "select", "email": "b@x.com"}


def test_interpret_reply_multi_candidate_out_of_range_number_is_unclear():
    pending = {"candidates": [{"name": "A", "email": "a@x.com"}]}
    assert ar.interpret_reply("5", pending) == {"action": "unclear", "email": None}


def test_interpret_reply_multi_candidate_yes_no_is_unclear_not_confirm():
    """"yes"/"no" only resolve a SINGLE-candidate prompt -- with multiple
    candidates there's genuine ambiguity, so a bare "yes" must not silently
    pick one."""
    pending = {"candidates": [
        {"name": "A", "email": "a@x.com"},
        {"name": "B", "email": "b@x.com"},
    ]}
    assert ar.interpret_reply("yes", pending) == {"action": "unclear", "email": None}


def test_interpret_reply_multi_candidate_ordinal_word_and_keyword():
    pending = {"candidates": [
        {"name": "A", "email": "rizwan.a@work.com"},
        {"name": "B", "email": "sheikrizwansr@gmail.com"},
    ]}
    for reply in ("the second one", "use the second Gmail", "second", "use the gmail one"):
        assert ar.interpret_reply(reply, pending) == {
            "action": "select", "email": "sheikrizwansr@gmail.com"}, reply
    assert ar.interpret_reply("the first one", pending)["email"] == "rizwan.a@work.com"
    assert ar.interpret_reply("the work one", pending)["email"] == "rizwan.a@work.com"


def test_interpret_reply_single_candidate_natural_affirmatives_confirm():
    pending = {"candidates": [{"name": "Jagan", "email": "jagan@x.com"}]}
    for reply in ("yes add him", "add him", "use that one", "sure, go ahead"):
        assert ar.interpret_reply(reply, pending) == {
            "action": "confirm", "email": "jagan@x.com"}, reply
