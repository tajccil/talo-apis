"""Tests for the read-only, multi-candidate Gmail sender resolver (US:
"intelligent email assistant" -- "Taj" must match every plausible sender,
never just an exact address, and never create a Person as a side effect)."""
from __future__ import annotations

from app.integrations.core import scope_registry
from app.models.person import Person
from app.services.sender_resolution_service import find_matching_senders, resolve_person_candidates


def _person(user, **kwargs):
    defaults = {"user_id": str(user.id), "status": "active"}
    defaults.update(kwargs)
    return Person(**defaults).save()


def test_full_email_address_returns_directly_with_no_db_lookup(make_user, app):
    user = make_user()
    # No Person exists at all -- an exact address needs no resolution.
    result = find_matching_senders(user, "someone@example.com")
    assert result == [{"name": "someone@example.com", "emails": ["someone@example.com"]}]


def test_matches_by_display_name(make_user, app):
    user = make_user()
    _person(user, display_name="Shaik Tajuddin", emails=["tajuddin@cortexcraft.com"])

    result = find_matching_senders(user, "Taj")
    assert result == [{"name": "Shaik Tajuddin", "emails": ["tajuddin@cortexcraft.com"]}]


def test_matches_by_alias_nickname(make_user, app):
    user = make_user()
    _person(
        user, display_name="Shaik Tajuddin", names=["Taj", "Tajuddin Shaik"],
        emails=["tajuddin@cortexcraft.com"],
    )

    result = find_matching_senders(user, "Taj")
    assert result == [{"name": "Shaik Tajuddin", "emails": ["tajuddin@cortexcraft.com"]}]


def test_matches_by_partial_email_local_part(make_user, app):
    user = make_user()
    # No display name/alias mentions "Taj" at all -- only the address does.
    _person(user, display_name="T. Shaik", emails=["taj.shaik@cortexcraft.com"])

    result = find_matching_senders(user, "Taj")
    assert result == [{"name": "T. Shaik", "emails": ["taj.shaik@cortexcraft.com"]}]


def test_multiple_matching_senders_are_all_returned_not_collapsed(make_user, app):
    user = make_user()
    _person(user, display_name="Shaik Tajuddin", emails=["tajuddin@cortexcraft.com"])
    _person(user, display_name="Taj Shaik", emails=["taj.shaik@cortexcraft.com"])

    result = find_matching_senders(user, "Taj")
    names = {r["name"] for r in result}
    assert names == {"Shaik Tajuddin", "Taj Shaik"}
    assert len(result) == 2


def test_no_match_returns_empty_list_and_creates_nothing(make_user, app):
    user = make_user()
    _person(user, display_name="Someone Else", emails=["else@example.com"])

    result = find_matching_senders(user, "Zzyzx")
    assert result == []
    # Read-only: the lookup must never create a Person as a side effect.
    assert Person.objects(user_id=str(user.id)).count() == 1


def test_candidate_with_no_known_email_is_excluded(make_user, app):
    user = make_user()
    # A name-only Person (e.g. from a bare mention) has nothing usable for from:.
    _person(user, display_name="Taj", emails=[])

    result = find_matching_senders(user, "Taj")
    assert result == []


def test_does_not_match_a_different_persons_unrelated_name(make_user, app):
    user = make_user()
    _person(user, display_name="Priya Patel", emails=["priya@example.com"])

    result = find_matching_senders(user, "Taj")
    assert result == []


def test_scoped_to_the_requesting_user_only(make_user, app):
    user_a = make_user(email="a@example.com")
    user_b = make_user(email="b@example.com")
    _person(user_a, display_name="Taj Shaik", emails=["taj@a-example.com"])

    assert find_matching_senders(user_b, "Taj") == []
    assert len(find_matching_senders(user_a, "Taj")) == 1


def test_merged_person_is_excluded(make_user, app):
    user = make_user()
    _person(user, display_name="Taj Shaik", emails=["old-taj@example.com"], status="merged")

    assert find_matching_senders(user, "Taj") == []


def test_blank_hint_returns_empty_list(make_user, app):
    user = make_user()
    assert find_matching_senders(user, "") == []
    assert find_matching_senders(user, "   ") == []


def test_person_with_multiple_emails_returns_all_of_them(make_user, app):
    user = make_user()
    _person(
        user, display_name="Shaik Tajuddin",
        emails=["tajuddin@cortexcraft.com", "taj.personal@gmail.com"],
    )

    result = find_matching_senders(user, "Taj")
    assert result == [{
        "name": "Shaik Tajuddin",
        "emails": ["tajuddin@cortexcraft.com", "taj.personal@gmail.com"],
    }]


# --- resolve_person_candidates: the full Contacts -> Gmail -> Outlook cascade ---

def _connect_outlook_mail(user):
    from app.integrations.core import crypto
    from app.models.connected_account import ConnectedAccount
    return ConnectedAccount(
        user_id=str(user.id), provider="microsoft", provider_account_id="ms-oid-1",
        granted_scopes=list(scope_registry.scopes_for("outlook_mail")),
        connection_status="active", encrypted_refresh_token=crypto.encrypt("rt"),
    ).save()


def test_cascade_short_circuits_on_a_db_hit_never_touching_live_search(make_user, app, connect_account, monkeypatch):
    from app.integrations.google.gmail_connector import GmailConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    _person(user, display_name="Shaik Tajuddin", emails=["tajuddin@cortexcraft.com"])

    def _boom(self, action, params):
        raise AssertionError("live Gmail search must not run when the DB already matched")

    monkeypatch.setattr(GmailConnector, "execute_read_action", _boom)
    result = resolve_person_candidates(user, "Taj")
    assert result == [{"name": "Shaik Tajuddin", "emails": ["tajuddin@cortexcraft.com"]}]


def test_cascade_falls_back_to_live_gmail_search_when_db_has_nothing(make_user, app, connect_account, monkeypatch):
    from app.integrations.google.gmail_connector import GmailConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))

    monkeypatch.setattr(
        GmailConnector, "execute_read_action",
        lambda self, action, params: {
            "messages": [{"from": "Shaik Tajuddin <taj.shaik@cortexcraft.ai>"}],
        } if action == "search_messages" else {},
    )
    result = resolve_person_candidates(user, "Taj")
    assert result == [{"name": "Shaik Tajuddin", "emails": ["taj.shaik@cortexcraft.ai"]}]


def test_cascade_falls_back_to_live_outlook_search_when_db_and_gmail_have_nothing(
    make_user, app, connect_account, monkeypatch,
):
    from app.integrations.google.gmail_connector import GmailConnector
    from app.integrations.microsoft.outlook_mail_connector import OutlookMailConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    _connect_outlook_mail(user)

    monkeypatch.setattr(
        GmailConnector, "execute_read_action",
        lambda self, action, params: {"messages": []},
    )
    monkeypatch.setattr(
        OutlookMailConnector, "execute_read_action",
        lambda self, action, params: {
            "messages": [{"from": "taj.shaik@cortexcraft.ai", "from_name": "Shaik Tajuddin"}],
        } if action == "search_messages" else {},
    )
    result = resolve_person_candidates(user, "Taj")
    assert result == [{"name": "Shaik Tajuddin", "emails": ["taj.shaik@cortexcraft.ai"]}]


def test_outlook_fallback_filters_out_a_free_text_body_mention(
    make_user, app, connect_account, monkeypatch,
):
    """Graph's $search on /me/messages is free-text (subject/body/sender), not
    sender-scoped like Gmail's from: operator -- a message that merely
    MENTIONS "Taj" in the body/subject, sent by someone unrelated, must not be
    treated as a confirmed sender match."""
    from app.integrations.google.gmail_connector import GmailConnector
    from app.integrations.microsoft.outlook_mail_connector import OutlookMailConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    _connect_outlook_mail(user)

    monkeypatch.setattr(GmailConnector, "execute_read_action", lambda self, action, params: {"messages": []})
    monkeypatch.setattr(
        OutlookMailConnector, "execute_read_action",
        lambda self, action, params: {
            "messages": [{"from": "random@vendor.com", "from_name": "Vendor Bot"}],
        },
    )
    assert resolve_person_candidates(user, "Taj") == []


def test_cascade_returns_empty_when_every_stage_comes_up_empty(make_user, app, connect_account, monkeypatch):
    from app.integrations.google.gmail_connector import GmailConnector
    from app.integrations.microsoft.outlook_mail_connector import OutlookMailConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    _connect_outlook_mail(user)

    monkeypatch.setattr(GmailConnector, "execute_read_action", lambda self, action, params: {"messages": []})
    monkeypatch.setattr(OutlookMailConnector, "execute_read_action", lambda self, action, params: {"messages": []})
    assert resolve_person_candidates(user, "Zzyzx") == []


def test_cascade_skips_unconnected_providers_without_calling_them(make_user, app, monkeypatch):
    from app.integrations.google.gmail_connector import GmailConnector
    from app.integrations.microsoft.outlook_mail_connector import OutlookMailConnector

    user = make_user()  # nothing connected at all

    def _boom(self, action, params):
        raise AssertionError("must not call an unconnected provider's connector")

    monkeypatch.setattr(GmailConnector, "execute_read_action", _boom)
    monkeypatch.setattr(OutlookMailConnector, "execute_read_action", _boom)
    assert resolve_person_candidates(user, "Taj") == []
