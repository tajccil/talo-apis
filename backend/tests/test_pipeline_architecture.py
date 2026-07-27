"""Architectural regression suite for the Calendar / Gmail / Contacts / Intent
pipeline — shared parsers and ranked planning, not phrase patches.

Covers the failure classes from the ChatGPT-behaviour audit:
  * time-range vs date
  * meridiem inheritance from conversation context
  * title filler stripping
  * bare inventory clarification
  * contact name vs phone
  * Gmail DSL normalisation
  * non-empty assistant replies
"""
from __future__ import annotations

from datetime import datetime

from app.automation import (
    collect_service as cs,
    domain_router,
    gmail_query,
    intent_plan,
    slot_filler,
)
from app.integrations.core import crypto, scope_registry
from app.integrations.google.contacts_connector import ContactsConnector
from app.models import ConnectedAccount

NOW = datetime(2026, 7, 22, 18, 0)  # evening — for meridiem context tests


# --- Phase 2: intent ranking / clarification --------------------------------

def test_bare_what_do_i_have_asks_clarification(app, make_user):
    with app.app_context():
        assert intent_plan.is_bare_inventory_ask("what do i have")
        assert cs._detect_tool(app.config, "what do i have") == intent_plan.CLARIFY_DOMAIN
        r = cs.collect(make_user(), app.config, "what do i have", state={}, now=NOW)
        assert r["reply"] == "clarify_domain"
        assert "calendar" in r["message"].lower()
        assert "email" in r["message"].lower()
        assert r["message"].strip()


def test_what_do_i_have_today_is_overview_not_clarify(app):
    with app.app_context():
        assert not intent_plan.is_bare_inventory_ask("what do i have today")
        assert cs._detect_tool(app.config, "what do i have today") == "daily_overview"


def test_domain_intents_rank_above_general(app):
    with app.app_context():
        cfg = app.config
        assert cs._detect_tool(cfg, "what mails do i have").startswith("gmail_")
        assert cs._detect_tool(cfg, "what contacts do i have") == "contacts_list_contacts"
        assert cs._detect_tool(cfg, "tell me rizwan number") == "contacts_search_contacts"
        # Named update with a time change — calendar update intent (not smalltalk).
        tool = cs._detect_tool(cfg, "update lunch to 4pm")
        assert tool and ("update" in tool or "calendar" in tool)


# --- Phase 3/6: entity extraction — time range vs date ----------------------

def test_time_range_is_not_a_date():
    assert slot_filler.resolve_date("update lunch from 3-4", NOW) is None
    assert slot_filler.resolve_date("7:15-7:45", NOW) is None
    out = slot_filler.extract_update_event("update lunch from 3-4", {}, [], NOW)
    assert out.get("title", "").lower() == "lunch"
    assert out.get("startTime") == "15:00"
    assert out.get("endTime") == "16:00"
    assert "startDate" not in out


def test_context_meridiem_inherited_on_update():
    # Existing event at 6 PM; user says "7:15-7:45" with no am/pm → PM.
    out = slot_filler.extract_update_event(
        "update the lunch from 7:15-7:45", {}, [], NOW, context_hour=18,
    )
    assert out["startTime"] == "19:15"
    assert out["endTime"] == "19:45"
    assert "startDate" not in out


def test_explicit_am_not_overridden_by_context():
    out = slot_filler.extract_update_event(
        "move it to 7:15am-7:45am", {}, [], NOW, context_hour=18,
    )
    assert out["startTime"] == "07:15"
    assert out["endTime"] == "07:45"


# --- Phase 7: title extraction ----------------------------------------------

def test_appointment_title_drops_filler():
    assert slot_filler.derive_activity_title(
        "schedule an appointment for me at noon"
    ) == "Appointment"
    assert slot_filler.derive_activity_title(
        "schedule an appointment for me at 3pm"
    ) == "Appointment"
    # Must never leave a dangling "at" / "for me".
    for msg in (
        "schedule an appointment for me at noon",
        "book an appointment for me at tomorrow morning",
    ):
        title = slot_filler.derive_activity_title(msg) or ""
        assert " at" not in title.lower()
        assert "for me" not in title.lower()


# --- Phase 8: Gmail DSL -----------------------------------------------------

def test_gmail_operators_are_valid():
    assert gmail_query.build_gmail_query("which mails are unread", now=NOW) == "in:inbox is:unread"
    assert "not" not in gmail_query.build_gmail_query("emails not seen yesterday", now=NOW)
    assert "is:unread" in gmail_query.build_gmail_query("emails not seen yesterday", now=NOW)
    q = gmail_query.build_gmail_query("day before yesterday mails", now=NOW)
    assert q.startswith("after:") and "before:" in q


# --- Phase 9: contacts name vs phone ----------------------------------------

def test_contact_update_entities_prefer_name():
    msg = "add a mobile number to Rizwan 8885851826"
    assert domain_router.classify(msg) == "contacts"
    changes = cs._parse_contact_update(msg)
    assert "8885851826" in changes["mobile_phone"].replace(" ", "")
    assert cs._contact_write_target(msg, changes).lower() == "rizwan"


def test_contact_update_executes_with_name(app, make_user, monkeypatch):
    contacts = [{
        "resource_name": "people/c1", "display_name": "Rizwan", "given_name": "Rizwan",
        "email": "rizwan@old.com", "emails": ["rizwan@old.com"], "phone": None,
    }]
    with app.app_context():
        user = make_user()
        ConnectedAccount(
            user_id=str(user.id), provider="google",
            provider_account_id=user.google_subject_id,
            granted_scopes=list(scope_registry.scopes_for("contacts")),
            connection_status="active", encrypted_refresh_token=crypto.encrypt("r"),
        ).save()
        monkeypatch.setattr(
            ContactsConnector, "execute_read_action",
            lambda s, a, p=None: {"contacts": contacts},
        )
        calls = []
        from app.automation import execution_policy
        monkeypatch.setattr(
            execution_policy, "run",
            lambda user, tool, payload, confirmed=False: calls.append((tool, payload))
            or {"status": "ok"},
        )
        r = cs.collect(user, app.config, "add a mobile number to Rizwan 8885851826",
                       state={}, now=NOW)
        assert r["reply"] == "contacts_write"
        assert "couldn't find" not in r["message"].lower()
        assert calls[0][0] == "contacts_update_contact"


# --- Phase 10: empty response guard -----------------------------------------

def test_empty_reply_never_emitted():
    out = cs._ensure_nonempty_reply({"matched": False, "reply": "x", "message": "   "})
    assert out["message"].strip()


# --- Phase 1: pipeline debug present ----------------------------------------

def test_pipeline_debug_attached(app, make_user):
    with app.app_context():
        r = cs.collect(make_user(), app.config, "what do i have", state={}, now=NOW)
        assert "pipeline_debug" in r
        assert r["pipeline_debug"].get("user_message")
