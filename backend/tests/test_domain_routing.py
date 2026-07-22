"""Phase 1 of the ChatGPT-behaviour work: domain-priority routing, contact
write intents (update/delete, both providers), and shared entity extraction.

Covers the reported failures #2, #3, #5, #6, #9, #10:
- a strong Contacts/Email noun routes within that domain, never to calendar;
- contact update/delete are wired end-to-end;
- entity extraction pulls the NAME out of a sentence (never the whole sentence).
Calendar / task / overview routing is asserted unchanged.
"""
from __future__ import annotations

from datetime import datetime

from app.automation import collect_service as cs
from app.automation import domain_router, slot_filler
from app.integrations.core import crypto, scope_registry
from app.integrations.google.contacts_connector import ContactsConnector
from app.integrations.microsoft.outlook_contacts_connector import OutlookContactsConnector
from app.models import ConnectedAccount, User

NOW = datetime(2026, 7, 22, 9, 0)


# ---------------- domain classifier (fast, no app) ----------------

def test_domain_priority_classifier():
    assert domain_router.classify("delete the Rizwan contact") == "contacts"
    assert domain_router.classify("update Rizwan's mobile number") == "contacts"
    assert domain_router.classify("is there any contact with the Rizwan") == "contacts"
    assert domain_router.classify("what's John's email") == "contacts"
    assert domain_router.classify("send email to bob@x.com") == "email"
    assert domain_router.classify("show my unread emails") == "email"
    assert domain_router.classify("email Bob a reminder about the sync") == "email"
    # Calendar / tasks / reminders / plain requests defer to the existing pipeline.
    assert domain_router.classify("schedule a meeting tomorrow at 4pm") is None
    assert domain_router.classify("remind me to call mom") is None
    assert domain_router.classify("what do I have today") is None
    assert domain_router.classify("add a task buy milk") is None


# ---------------- entity extraction (#3/#9) ----------------

def test_entity_extraction_pulls_the_name_only():
    assert slot_filler.extract_person_query("is there any contact with the Rizwan") == "Rizwan"
    assert slot_filler.extract_person_query("find John's contact") == "John"
    assert slot_filler.extract_person_query("who is nidhi@x.com") == "nidhi@x.com"
    assert slot_filler.extract_person_query("look up 98765 43210") == "98765 43210"
    # A list request is not a named search.
    assert slot_filler.extract_person_query("what contacts do I have") == ""
    # A literal instruction with no contact/email noun never reaches contact
    # search in the first place (the domain router gates it), so a garbage
    # extraction can't be sent as a query.
    assert domain_router.classify("hey i told you to add not to") is None


# ---------------- _detect_tool routing (#2/#5/#10) ----------------

def test_detect_tool_domain_routing(app):
    with app.app_context():
        cfg = app.config
        assert cs._detect_tool(cfg, "delete the Rizwan contact") == "contacts_delete_contact"
        assert cs._detect_tool(cfg, "update Rizwan's mobile number") == "contacts_update_contact"
        assert cs._detect_tool(cfg, "is there any contact with the Rizwan") == "contacts_search_contacts"
        assert cs._detect_tool(cfg, "show my contacts") == "contacts_list_contacts"
        assert cs._detect_tool(cfg, "send email to bob@x.com") == "gmail_send_message"
        assert cs._detect_tool(cfg, "email Bob a reminder about the sync") == "gmail_send_message"
        # Unchanged domains.
        assert cs._detect_tool(cfg, "schedule a meeting tomorrow at 4pm") == "calendar_create_event"
        assert cs._detect_tool(cfg, "remind me to call mom") == "create_reminder"
        assert cs._detect_tool(cfg, "what do I have today") == "daily_overview"


# ---------------- contact update/delete end-to-end (#6/#1/#2) ----------------

_GOOGLE_CONTACTS = [
    {"resource_name": "people/c1", "display_name": "Rizwan", "given_name": "Rizwan",
     "email": "rizwan@old.com", "emails": ["rizwan@old.com"], "phone": "+91 111"},
    {"resource_name": "people/c2", "display_name": "Nidhi", "given_name": "Nidhi",
     "email": "nidhi@x.com", "emails": ["nidhi@x.com"], "phone": None},
]


def _google_contacts(user):
    connect = ConnectedAccount(
        user_id=str(user.id), provider="google", provider_account_id=user.google_subject_id,
        granted_scopes=list(scope_registry.scopes_for("contacts")), connection_status="active",
        encrypted_refresh_token=crypto.encrypt("r"))
    connect.save()


def _capture_writes(monkeypatch):
    calls = []
    from app.automation import execution_policy
    monkeypatch.setattr(execution_policy, "run",
                        lambda user, tool, payload, confirmed=False: calls.append((tool, payload))
                        or {"status": "ok"})
    return calls


def test_contact_update_executes(app, make_user, monkeypatch):
    with app.app_context():
        user = make_user()
        _google_contacts(user)
        monkeypatch.setattr(ContactsConnector, "execute_read_action",
                            lambda s, a, p=None: {"contacts": _GOOGLE_CONTACTS})
        calls = _capture_writes(monkeypatch)
        r = cs.collect(user, app.config, "update Rizwan's email to rizwanashu625@gmail.com",
                       state={}, now=NOW)
        assert r["reply"] == "contacts_write" and "updated rizwan" in r["message"].lower()
        assert calls == [("contacts_update_contact",
                          {"resource_name": "people/c1", "email": "rizwanashu625@gmail.com"})]


def test_contact_update_mobile_number(app, make_user, monkeypatch):
    with app.app_context():
        user = make_user()
        _google_contacts(user)
        monkeypatch.setattr(ContactsConnector, "execute_read_action",
                            lambda s, a, p=None: {"contacts": _GOOGLE_CONTACTS})
        calls = _capture_writes(monkeypatch)
        r = cs.collect(user, app.config, "update Rizwan mobile number to 98765 43210", state={}, now=NOW)
        assert r["reply"] == "contacts_write"
        assert calls[0][0] == "contacts_update_contact"
        assert calls[0][1] == {"resource_name": "people/c1", "mobile_phone": "98765 43210"}


def test_contact_delete_routes_and_executes(app, make_user, monkeypatch):
    with app.app_context():
        user = make_user()
        _google_contacts(user)
        monkeypatch.setattr(ContactsConnector, "execute_read_action",
                            lambda s, a, p=None: {"contacts": _GOOGLE_CONTACTS})
        calls = _capture_writes(monkeypatch)
        r = cs.collect(user, app.config, "delete the Nidhi contact", state={}, now=NOW)
        assert r["reply"] == "contacts_write" and "deleted nidhi" in r["message"].lower()
        assert calls == [("contacts_delete_contact", {"resource_name": "people/c2"})]


def test_contact_update_unknown_name(app, make_user, monkeypatch):
    with app.app_context():
        user = make_user()
        _google_contacts(user)
        monkeypatch.setattr(ContactsConnector, "execute_read_action",
                            lambda s, a, p=None: {"contacts": _GOOGLE_CONTACTS})
        calls = _capture_writes(monkeypatch)
        r = cs.collect(user, app.config, "update Zephyr's email to z@x.com", state={}, now=NOW)
        assert r["reply"] == "contacts_write" and "couldn't find" in r["message"].lower()
        assert calls == []  # nothing written for an unknown contact


def test_outlook_contact_write_capabilities_exist():
    caps = {c["name"] for c in OutlookContactsConnector.CAPABILITIES}
    assert {"update_contact", "delete_contact"} <= caps
    assert hasattr(OutlookContactsConnector, "execute_update_contact")
    assert hasattr(OutlookContactsConnector, "execute_delete_contact")
