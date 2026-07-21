"""`list_contacts` returns only real address-book contacts, with phone numbers.

Regression coverage:
- only Google/Outlook contacts (NOT email senders / calendar attendees / Person DB)
- automated / notification / calendar-resource / group addresses filtered out
- primary phone shown (type-priority), "Not available" when absent
- de-duplicated by email, sorted by display name, count = filtered contacts
Attendee resolution / email search / Person DB are untouched by this change.
"""
from __future__ import annotations

from datetime import datetime

from app.automation import collect_service as cs
from app.integrations.core import scope_registry
from app.integrations.google.contacts_connector import ContactsConnector, _pick_phone as g_pick
from app.integrations.microsoft import outlook_contacts_connector as oc
from app.models.person import Person

NOW = datetime(2026, 7, 23, 9, 0)


def _person(user, **kw):
    d = {"user_id": str(user.id), "status": "active"}
    d.update(kw)
    return Person(**d).save()


# ---------------- connector phone-priority (unit) ----------------

def test_google_pick_phone_priority():
    assert g_pick([{"type": "home", "value": "H"}, {"type": "mobile", "value": "M"}]) == "M"
    assert g_pick([{"type": "work", "value": "W"}, {"type": "home", "value": "H"}]) == "W"
    assert g_pick([{"type": "iPhone", "value": "I"}, {"type": "home", "value": "H"}]) == "I"
    assert g_pick([{"type": "other", "value": "O"}]) == "O"  # first available
    assert g_pick([]) is None


def test_outlook_pick_phone_priority():
    assert oc._pick_phone({"mobilePhone": "M", "businessPhones": ["W"]}) == "M"
    assert oc._pick_phone({"businessPhones": ["W"], "homePhones": ["H"]}) == "W"
    assert oc._pick_phone({"homePhones": ["H"]}) == "H"
    assert oc._pick_phone({}) is None


def test_non_contact_address_filter():
    for e in ("noreply@email.openai.com", "mailer-daemon@x.com", "notifications@x.com",
              "postmaster@x.com", "room@resource.calendar.google.com",
              "team@group.calendar.google.com", "account-security-noreply@microsoft.com",
              "drive-shares-noreply@google.com"):
        assert cs._is_non_contact_address(e), e
    for e in ("rizwanashu625@gmail.com", "nidhi@cortexcraft.ai", "harish.g@cortexcraft.ai"):
        assert not cs._is_non_contact_address(e), e


# ---------------- end-to-end list_contacts ----------------

def test_list_contacts_real_only_with_phones(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("contacts"))
    # An email-only identity in the Person DB must NOT be treated as a contact.
    _person(user, display_name="Email Only", emails=["someone@random.com"], origin="email")

    monkeypatch.setattr(ContactsConnector, "execute_read_action", lambda s, a, p=None: {"contacts": [
        {"display_name": "Rizwan", "email": "rizwanashu625@gmail.com", "phone": "+91 9876543210"},
        {"display_name": "Nidhi Nagabhushan", "email": "nidhi@cortexcraft.ai", "phone": "+91 9123456789"},
        {"display_name": "Harish G", "email": "harish.g@cortexcraft.ai", "phone": None},
        {"display_name": "Harish G", "email": "harish.g@cortexcraft.ai", "phone": None},  # dup
        # Junk that must never appear in a contacts list:
        {"display_name": "ChatGPT", "email": "noreply@email.openai.com"},
        {"display_name": "Mail Delivery Subsystem", "email": "mailer-daemon@x.com"},
        {"display_name": "Google Docs", "email": "notifications@x.com"},
        {"display_name": "Room A", "email": "room@resource.calendar.google.com"},
        {"display_name": "Team Cal", "email": "team@group.calendar.google.com"},
    ], "count": 9})

    r = cs.collect(user, app.config, "what contacts do I have?", state={}, now=NOW)
    assert r["reply"] == "contacts_list", r

    names = [c["name"] for c in r["result"]["contacts"]]
    # Only the three real contacts, de-duplicated, sorted by name.
    assert names == ["Harish G", "Nidhi Nagabhushan", "Rizwan"]
    assert r["result"]["count"] == 3
    assert r["message"].startswith("You have 3 contacts.")

    # Person DB / email-sender identity excluded.
    assert "someone@random.com" not in r["message"]
    # All junk filtered.
    for junk in ("noreply@email.openai.com", "mailer-daemon", "notifications@x.com",
                 "resource.calendar.google.com", "group.calendar.google.com"):
        assert junk not in r["message"], junk

    # Phone display: value when present, "Not available" when absent.
    assert "Email: rizwanashu625@gmail.com" in r["message"]
    assert "Mobile: +91 9876543210" in r["message"]
    assert "Mobile: Not available" in r["message"]  # Harish G
    # Structured contract carries phone (null when unknown).
    harish = next(c for c in r["result"]["contacts"] if c["name"] == "Harish G")
    assert harish["phone"] is None
    rizwan = next(c for c in r["result"]["contacts"] if c["name"] == "Rizwan")
    assert rizwan["phone"] == "+91 9876543210"


def test_list_contacts_none_connected_falls_through(app, make_user, monkeypatch):
    user = make_user()  # no contacts service connected
    r = cs.collect(user, app.config, "show my contacts", state={}, now=NOW)
    # No contacts service -> not a contacts_list answer (connect prompt / other).
    assert r.get("reply") != "contacts_list"


# ---------------- contact SEARCH: fields, phone-norm, ranking, no-match ----------------

_CONTACTS = [
    {"display_name": "Rizwan", "given_name": "Rizwan",
     "email": "rizwanashu625@gmail.com", "emails": ["rizwanashu625@gmail.com"], "phone": "+91 9876543210"},
    {"display_name": "Sheik Rizwan", "given_name": "Sheik", "family_name": "Rizwan",
     "email": "sheik.rizwan@cortexcraft.ai", "emails": ["sheik.rizwan@cortexcraft.ai"], "phone": None},
    {"display_name": "Nidhi Nagabhushan", "given_name": "Nidhi",
     "email": "nidhi@cortexcraft.ai", "emails": ["nidhi@cortexcraft.ai"], "phone": "+91 9123456789"},
]


def _wire(monkeypatch, rows):
    monkeypatch.setattr(ContactsConnector, "execute_read_action",
                        lambda s, a, p=None: {"contacts": rows, "count": len(rows)})


def _search(app, user, msg):
    return cs.collect(user, app.config, msg, state={}, now=NOW)


def test_normalize_phone():
    assert cs._normalize_phone("+91 98765-43210") == "919876543210"
    assert cs._normalize_phone("(987) 654 3210") == "9876543210"
    assert cs._normalize_phone(None) == ""


def test_search_by_name_ranks_exact_first(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("contacts"))
    _wire(monkeypatch, _CONTACTS)
    r = _search(app, user, "find rizwan contact")
    assert r["reply"] == "contacts_search", r
    names = [c["name"] for c in r["result"]["contacts"]]
    assert names[0] == "Rizwan"          # exact display-name ranks above partial
    assert "Sheik Rizwan" in names       # partial still returned
    assert "Mobile: +91 9876543210" in r["message"]


def test_search_by_phone_normalized(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("contacts"))
    _wire(monkeypatch, _CONTACTS)
    r = _search(app, user, "look up 9123456789")
    assert r["reply"] == "contacts_search"
    assert r["result"]["count"] == 1 and r["result"]["contacts"][0]["name"] == "Nidhi Nagabhushan"


def test_search_by_number_phrase_routes_and_shows_phone(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("contacts"))
    _wire(monkeypatch, _CONTACTS)
    r = _search(app, user, "what is nidhi's number")
    assert r["reply"] == "contacts_search", r
    assert "+91 9123456789" in r["message"]


def test_search_by_email(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("contacts"))
    _wire(monkeypatch, _CONTACTS)
    r = _search(app, user, "email of rizwan")
    assert r["reply"] == "contacts_search"
    assert any(c["email"] == "rizwanashu625@gmail.com" for c in r["result"]["contacts"])


def test_search_no_match_states_searched_fields(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("contacts"))
    _wire(monkeypatch, _CONTACTS)
    r = _search(app, user, "find zzzz contact")
    assert r["reply"] == "contacts_search" and r["result"]["count"] == 0
    assert "name, email and phone" in r["message"].lower()


def test_contact_lookup_detector_does_not_steal_calendar_or_email():
    # Must NOT fire on calendar/email/task requests (keeps those flows unchanged).
    for msg in ("what's on my calendar today", "show my unread email",
                "schedule a meeting tomorrow at 4pm", "add a task buy milk"):
        assert not cs._is_contact_lookup(msg), msg
    # Does fire on clear contact lookups.
    for msg in ("what's rizwan's number", "email of john", "look up 9123456789"):
        assert cs._is_contact_lookup(msg), msg
