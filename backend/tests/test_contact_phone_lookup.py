"""Contact phone sync + reverse phone lookup (Epic contact pipeline).

Covers:
- Google / Microsoft sync normalizers persist phone numbers
- Entity linking writes phones onto Person
- Exact + normalized phone search
- Multi-turn: "Whose number is this?" → "8885851826"
- Single-turn: "Whose number is 8885851826?"
- Unknown number + duplicate numbers
"""
from __future__ import annotations

from datetime import datetime

from app.automation import collect_service as cs
from app.automation import domain_router
from app.integrations.core import scope_registry
from app.integrations.google import sync_normalizers as g_norm
from app.integrations.google.contacts_connector import ContactsConnector
from app.integrations.microsoft import sync_normalizers as ms_norm
from app.integrations.microsoft import outlook_contacts_connector as oc
from app.models.person import Person
from app.services import entity_linking_service as linking
from app.services import knowledge_ingest_service as ingest

NOW = datetime(2026, 7, 23, 9, 0)

_CONTACTS = [
    {"display_name": "John Doe", "email": "john@example.com", "emails": ["john@example.com"],
     "phone": "+91 8885851826", "phones": ["+91 8885851826"]},
    {"display_name": "Nidhi Nagabhushan", "email": "nidhi@cortexcraft.ai",
     "emails": ["nidhi@cortexcraft.ai"], "phone": "+91 9123456789", "phones": ["+91 9123456789"]},
    {"display_name": "Dup A", "email": "a@example.com", "emails": ["a@example.com"],
     "phone": "8885851826", "phones": ["8885851826"]},
    {"display_name": "Dup B", "email": "b@example.com", "emails": ["b@example.com"],
     "phone": "+91-8885851826", "phones": ["+91-8885851826"]},
]


def _wire(monkeypatch, contacts=_CONTACTS):
    monkeypatch.setattr(
        ContactsConnector, "execute_read_action",
        lambda s, a, p=None: {"contacts": contacts, "count": len(contacts)},
    )


def _search(app, user, message, state=None):
    return cs.collect(user, app.config, message, state=state or {}, now=NOW)


# ---------- sync stores phones ----------

def test_google_normalize_contact_persists_phone_numbers():
    raw = {
        "resourceName": "people/c1",
        "etag": "e1",
        "names": [{"displayName": "Ada Lovelace", "givenName": "Ada", "familyName": "Lovelace"}],
        "emailAddresses": [{"value": "ada@example.com"}],
        "phoneNumbers": [
            {"value": "+91 88858 51826", "type": "mobile"},
            {"value": "080-12345678", "type": "work"},
        ],
        "organizations": [{"name": "Analytical", "title": "Engineer"}],
    }
    n = g_norm.normalize_contact(raw)
    assert n is not None
    assert n["raw"]["phones"] == ["+91 88858 51826", "080-12345678"]
    assert n["raw"]["mobile_phone"] == "+91 88858 51826"
    assert n["raw"]["self"]["phone"] == "+91 88858 51826"


def test_microsoft_normalize_contact_persists_all_phone_fields():
    raw = {
        "id": "oc1",
        "displayName": "Grace Hopper",
        "givenName": "Grace",
        "surname": "Hopper",
        "emailAddresses": [{"address": "grace@example.com"}],
        "mobilePhone": "+91 8885851826",
        "businessPhones": ["080-11112222"],
        "homePhones": ["080-33334444"],
        "companyName": "Navy",
        "jobTitle": "Admiral",
    }
    n = ms_norm.normalize_contact(raw)
    assert n is not None
    assert n["raw"]["mobile_phone"] == "+91 8885851826"
    assert n["raw"]["phones"] == ["+91 8885851826", "080-11112222", "080-33334444"]
    assert n["raw"]["business_phones"] == ["080-11112222"]
    assert n["raw"]["home_phones"] == ["080-33334444"]


def test_outlook_sync_select_includes_phone_fields():
    src = oc.OutlookContactsConnector.SYNC_SOURCES[0]
    select = src["select"]
    assert "mobilePhone" in select
    assert "businessPhones" in select
    assert "homePhones" in select


def test_google_contacts_sync_source_requests_phone_numbers():
    assert "phoneNumbers" in ContactsConnector.__dict__.get("PERSON_FIELDS", "") or \
        "phoneNumbers" in __import__(
            "app.integrations.google.contacts_connector", fromlist=["PERSON_FIELDS"]
        ).PERSON_FIELDS
    assert any(s.get("resource") == "contacts" for s in ContactsConnector.SYNC_SOURCES)


def test_contact_sync_seeds_person_phones(app, make_user):
    user = make_user()
    contact = ms_norm.normalize_contact({
        "id": "c-phone",
        "displayName": "John Doe",
        "emailAddresses": [{"address": "john@example.com"}],
        "mobilePhone": "+91 8885851826",
        "businessPhones": ["080-99998888"],
        "homePhones": [],
    })
    item, _ = ingest.persist_item(str(user.id), "outlook_contacts", "contact", contact)
    linking.link_knowledge_item(item)
    person = Person.objects(user_id=str(user.id), emails="john@example.com").first()
    assert person is not None
    assert "+91 8885851826" in (person.phones or [])
    assert "080-99998888" in (person.phones or [])


# ---------- phone normalization / match ----------

def test_normalize_and_match_country_variants():
    assert cs._normalize_phone("+91 88858 51826") == "918885851826"
    assert cs._normalize_phone("+91-8885851826") == "918885851826"
    assert cs._normalize_phone("8885851826") == "8885851826"
    exact, norm = cs._phones_match("8885851826", "+91 88858 51826")
    assert exact is False and norm is True
    exact2, _ = cs._phones_match("918885851826", "+91-8885851826")
    assert exact2 is True


# ---------- lookup intents ----------

def test_domain_routes_reverse_and_single_turn_phone_queries():
    for msg in (
        "Whose number is this?",
        "Whose contact is this?",
        "Who owns this number?",
        "Identify this number",
        "Whose number is 8885851826?",
        "Who owns 8885851826?",
        "Find contact 8885851826",
        "Tell me whose contact is 8885851826",
        "Search number 8885851826",
        "8885851826",
    ):
        assert domain_router.is_contacts(msg), msg


def test_single_turn_whose_number_is_digits(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("contacts"))
    _wire(monkeypatch, [
        {"display_name": "John Doe", "email": "john@example.com", "emails": ["john@example.com"],
         "phone": "+91 8885851826", "phones": ["+91 8885851826"]},
    ])
    r = _search(app, user, "Whose number is 8885851826?")
    assert r["reply"] == "contacts_search", r
    assert r["result"]["count"] >= 1
    assert "John Doe" in r["message"]
    assert "Phone:" in r["message"]
    assert "Email: john@example.com" in r["message"]


def test_multi_turn_whose_number_then_digits(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("contacts"))
    _wire(monkeypatch, [
        {"display_name": "John Doe", "email": "john@example.com", "emails": ["john@example.com"],
         "phone": "+91 8885851826", "phones": ["+91 8885851826"]},
    ])
    first = _search(app, user, "Whose number is this?")
    assert first["reply"] == "contacts_phone_lookup", first
    assert first.get("state")
    assert cs.PENDING_PHONE_LOOKUP in (first["state"].get("calendar_context") or {})

    second = _search(app, user, "8885851826", state=first["state"])
    assert second["reply"] == "contacts_search", second
    assert second["result"]["count"] == 1
    assert second["result"]["contacts"][0]["name"] == "John Doe"
    assert "John Doe" in second["message"]
    assert "Phone:" in second["message"]


def test_lookup_unknown_number(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("contacts"))
    _wire(monkeypatch, [
        {"display_name": "John Doe", "email": "john@example.com", "emails": ["john@example.com"],
         "phone": "+91 8885851826", "phones": ["+91 8885851826"]},
    ])
    r = _search(app, user, "Whose number is 9999999999?")
    assert r["reply"] == "contacts_search"
    assert r["result"]["count"] == 0
    assert "couldn't find any contact matching phone number" in r["message"].lower()


def test_lookup_duplicate_phone_numbers(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("contacts"))
    _wire(monkeypatch, [
        {"display_name": "Dup A", "email": "a@example.com", "emails": ["a@example.com"],
         "phone": "8885851826", "phones": ["8885851826"]},
        {"display_name": "Dup B", "email": "b@example.com", "emails": ["b@example.com"],
         "phone": "+91-8885851826", "phones": ["+91-8885851826"]},
    ])
    r = _search(app, user, "Search number 8885851826")
    assert r["reply"] == "contacts_search"
    assert r["result"]["count"] == 2
    names = {c["name"] for c in r["result"]["contacts"]}
    assert names == {"Dup A", "Dup B"}
    assert "multiple contacts" in r["message"].lower()


def test_lookup_by_normalized_number(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("contacts"))
    _wire(monkeypatch, [
        {"display_name": "John Doe", "email": "john@example.com", "emails": ["john@example.com"],
         "phone": "+91 88858 51826", "phones": ["+91 88858 51826"]},
    ])
    r = _search(app, user, "Find contact 8885851826")
    assert r["result"]["count"] == 1
    assert r["result"]["contacts"][0]["name"] == "John Doe"


def test_phone_only_contact_is_searchable(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("contacts"))
    _wire(monkeypatch, [
        {"display_name": "Phone Only", "email": None, "emails": [],
         "phone": "8885851826", "phones": ["8885851826"]},
    ])
    r = _search(app, user, "8885851826")
    assert r["reply"] == "contacts_search"
    assert r["result"]["count"] == 1
    assert r["result"]["contacts"][0]["name"] == "Phone Only"


def test_enrich_contact_phones_refreshes_from_live_search(app, make_user, monkeypatch):
    """Email-only match should pick up phones from a live People search, never invent."""
    user = make_user()
    contact = {
        "name": "Rizwan", "email": "rizwan@example.com", "emails": ["rizwan@example.com"],
        "phone": None, "phones": [], "service": "contacts",
    }

    def fake_read(_user, tool, params):
        assert tool == "contacts_search_contacts"
        assert params["query"] == "rizwan@example.com"
        return {
            "contacts": [{
                "display_name": "Rizwan", "email": "rizwan@example.com",
                "emails": ["rizwan@example.com"],
                "phone": "8885851826", "phones": ["8885851826"],
            }],
        }

    monkeypatch.setattr(cs.tool_registry, "run_read", fake_read)
    monkeypatch.setattr(cs.pp, "has_service", lambda u, s: s == "contacts")
    out = cs._enrich_contact_phones(user, contact)
    assert out["phone"] == "8885851826"
    assert out["phones"] == ["8885851826"]
    monkeypatch.setattr(cs.tool_registry, "run_read", lambda *a, **k: {"contacts": []})
    bare = cs._enrich_contact_phones(user, {
        "name": "X", "email": "x@y.com", "emails": ["x@y.com"],
        "phone": None, "phones": [], "service": "contacts",
    })
    assert bare.get("phone") is None
