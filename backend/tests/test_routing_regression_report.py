"""Regression coverage for the routing / entity / Gmail-DSL report failures.

Every utterance below used to mis-route to calendar, knowledge, or smalltalk,
or to extract the wrong entity / emit an invalid Gmail query.
"""
from __future__ import annotations

from datetime import datetime

from app.automation import collect_service as cs
from app.automation import daily_overview, domain_router, gmail_query, slot_filler
from app.integrations.core import crypto, scope_registry
from app.integrations.google.contacts_connector import ContactsConnector
from app.models import ConnectedAccount

NOW = datetime(2026, 7, 22, 9, 0)


# --- Problem 1 / 6: mail + contacts beat overview / knowledge ---------------

def test_mails_route_to_gmail_not_overview_or_knowledge(app):
    with app.app_context():
        cfg = dict(app.config)
        cfg["KNOWLEDGE_SYNC_ENABLED"] = True
        for msg, tool in (
            ("what mails do i have", "gmail_search_messages"),
            ("what do i have emails", "gmail_search_messages"),
            ("which mails i had not read", "gmail_search_messages"),
            ("what mails yesterday", "gmail_search_messages"),
            ("day before yesterday mails", "gmail_search_messages"),
            ("draft mails", "gmail_list_drafts"),
        ):
            assert domain_router.classify(msg) == "email", msg
            assert cs._detect_tool(cfg, msg, now=NOW) == tool, msg
            assert daily_overview.is_overview_request(msg) is False, msg


def test_contacts_list_beats_daily_overview(app):
    with app.app_context():
        cfg = app.config
        for msg in (
            "what do i have in my contacts",
            "ok what do i have in my contacts",
            "show my contacts",
            "I need mobile numbers",
        ):
            assert domain_router.classify(msg) == "contacts", msg
            assert cs._detect_tool(cfg, msg, now=NOW) == "contacts_list_contacts", msg
            assert daily_overview.is_overview_request(msg) is False, msg


# --- Problem 4 / 9: contact lookup synonyms + modifiers ---------------------

def test_contact_lookup_synonyms_route_to_search(app):
    with app.app_context():
        cfg = app.config
        for msg, person in (
            ("tell me rizwan number", "rizwan"),
            ("what is harish number", "harish"),
            ("tell me rizwan email", "rizwan"),
            ("rizwan mail", "rizwan"),
            ("rizwan mail id", "rizwan"),
            ("show me both mobile numbers with email of pooja", "pooja"),
        ):
            assert domain_router.classify(msg) == "contacts", msg
            assert cs._detect_tool(cfg, msg, now=NOW) == "contacts_search_contacts", msg
            assert slot_filler.extract_person_query(msg).lower() == person, msg


# --- Problem 2 / 3 / 5: update target is the name, not the phone ------------

def test_add_mobile_extracts_name_not_phone():
    msg = "add a mobile number to rizwan 8885851826"
    assert domain_router.classify(msg) == "contacts"
    changes = cs._parse_contact_update(msg)
    assert changes.get("mobile_phone", "").replace(" ", "") == "8885851826"
    assert cs._contact_write_target(msg, changes).lower() == "rizwan"
    # Default extract_person_query still prefers phone (lookup-by-number);
    # write path must prefer the name.
    assert slot_filler.extract_person_query(msg) == "8885851826"
    assert slot_filler.extract_person_query(msg, prefer_name=True).lower() == "rizwan"


def test_add_mobile_update_executes(app, make_user, monkeypatch):
    contacts = [
        {"resource_name": "people/c1", "display_name": "Rizwan", "given_name": "Rizwan",
         "email": "rizwan@old.com", "emails": ["rizwan@old.com"], "phone": None},
    ]
    with app.app_context():
        user = make_user()
        ConnectedAccount(
            user_id=str(user.id), provider="google", provider_account_id=user.google_subject_id,
            granted_scopes=list(scope_registry.scopes_for("contacts")), connection_status="active",
            encrypted_refresh_token=crypto.encrypt("r"),
        ).save()
        monkeypatch.setattr(ContactsConnector, "execute_read_action",
                            lambda s, a, p=None: {"contacts": contacts})
        calls = []
        from app.automation import execution_policy
        monkeypatch.setattr(
            execution_policy, "run",
            lambda user, tool, payload, confirmed=False: calls.append((tool, payload)) or {"status": "ok"},
        )
        r = cs.collect(user, app.config, "add a mobile number to rizwan 8885851826",
                       state={}, now=NOW)
        assert r["reply"] == "contacts_write"
        assert "couldn't find" not in r["message"].lower()
        assert calls and calls[0][0] == "contacts_update_contact"
        assert calls[0][1]["resource_name"] == "people/c1"
        assert "8885851826" in calls[0][1]["mobile_phone"].replace(" ", "")


# --- Problem 7: Gmail DSL normalisation -------------------------------------

def test_gmail_unread_synonyms_and_day_before_yesterday():
    assert gmail_query.build_gmail_query(
        "which emails i got yesterday and which are pending", now=NOW
    ) == "after:2026/07/21 before:2026/07/22 is:unread"
    assert gmail_query.build_gmail_query(
        "which mails i had not read", now=NOW
    ) == "in:inbox is:unread"
    assert gmail_query.build_gmail_query(
        "emails not seen yesterday", now=NOW
    ) == "after:2026/07/21 before:2026/07/22 is:unread"
    assert "not" not in gmail_query.build_gmail_query("emails not seen yesterday", now=NOW)
    assert "seen" not in gmail_query.build_gmail_query("emails not seen yesterday", now=NOW)
    assert gmail_query.build_gmail_query(
        "day before yesterday mails", now=NOW
    ) == "after:2026/07/20 before:2026/07/21"


# --- Problem 10: empty assistant reply guard --------------------------------

def test_empty_reply_guard_fills_message():
    out = cs._ensure_nonempty_reply({"matched": False, "reply": "context_reply", "message": ""})
    assert out["message"].strip()
    # Complete matched writes without prose stay untouched.
    keep = {"matched": True, "complete": True, "tool": "calendar_create_event"}
    assert cs._ensure_nonempty_reply(keep) is keep or cs._ensure_nonempty_reply(keep) == keep
