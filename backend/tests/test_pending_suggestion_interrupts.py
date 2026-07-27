"""Conversation management: the user's latest intent always outranks a
pending suggestion (US: "Golden Rule -- suggestions are optional, user intent
is mandatory"). A pending scheduling-conflict prompt, an attendee-confirm
disambiguation, or a provider clarification must never block or swallow a
brand-new, unrelated request -- but a genuine answer to the pending question
("yes", a number, a same-topic refinement) must still work exactly as before.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from app.automation import calendar_flow, collect_service
from app.integrations.core import crypto, scope_registry
from app.models import ConnectedAccount
from app.models.person import Person

TZ = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 7, 15, 10, 0, tzinfo=TZ)


def _event(summary, start_iso, end_iso, location=None):
    return {
        "id": summary.lower().replace(" ", "-"),
        "summary": summary,
        "start": {"dateTime": start_iso},
        "end": {"dateTime": end_iso},
        "location": location,
    }


def _person(user, **kwargs):
    defaults = {"user_id": str(user.id), "status": "active"}
    defaults.update(kwargs)
    return Person(**defaults).save()


# --- pending_conflict ---------------------------------------------------

def _pending_conflict_turn1(user, app, monkeypatch):
    monkeypatch.setattr(
        calendar_flow, "list_events_between",
        lambda u, provider, start, end: [
            _event("Interview", "2026-07-15T15:00:00+05:30", "2026-07-15T16:05:00+05:30"),
        ],
    )
    turn1 = collect_service.collect(
        user, app.config, "book hospital appointment today at 4pm for 30 minutes", None, now=NOW,
    )
    assert turn1["reply"] == "schedule_conflict"
    return turn1


def test_unrelated_question_interrupts_a_pending_conflict(app, make_user, connect_account, monkeypatch):
    """The user's own example: "I found a scheduling conflict" pending, then
    "what's on my calendar today?" -- must answer the calendar question
    directly, not re-surface or silently corrupt the paused conflict."""
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    turn1 = _pending_conflict_turn1(user, app, monkeypatch)

    turn2 = collect_service.collect(user, app.config, "what's on my calendar today", turn1["state"], now=NOW)
    assert turn2.get("reply") != "schedule_conflict"
    assert turn2["matched"] is True
    assert turn2["tool"] == "calendar_list_events"


def test_same_topic_refinement_still_works_after_conflict(app, make_user, connect_account, monkeypatch):
    """Regression: "make it 6pm instead" is not a recognized conflict answer,
    but it's also not a brand-new intent -- must still refine the SAME paused
    request (same intent throughout -- possibly re-triggering a fresh conflict
    check against the new proposed time, which is itself correct, documented
    behavior), never treated as an unrelated switch (which would show a
    completely different intent, e.g. calendar_list_events/weather)."""
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    turn1 = _pending_conflict_turn1(user, app, monkeypatch)

    turn2 = collect_service.collect(user, app.config, "make it 6pm instead", turn1["state"], now=NOW)
    assert turn2["intent"] == turn1["intent"]
    assert turn2.get("collected", {}).get("startTime") != "16:00" or turn2.get("collected", {}).get("endTime") != "16:30"


def test_proceed_reply_still_works_after_conflict(app, make_user, connect_account, monkeypatch):
    """Regression: a recognized conflict answer must be completely unaffected
    by the new unrelated-intent check (it's checked first)."""
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    from tests.test_event_resolution import _mock_calendar_list
    _mock_calendar_list(monkeypatch, [])  # resolved create executes (backend-owned)
    turn1 = _pending_conflict_turn1(user, app, monkeypatch)

    turn2 = collect_service.collect(user, app.config, "schedule it anyway", turn1["state"], now=NOW)
    assert turn2["complete"] is True
    assert turn2["executed"] is True
    assert turn2["result"]["start"] == "2026-07-15T16:00:00"


# --- pending_attendee_confirm --------------------------------------------

def test_unrelated_question_interrupts_a_single_candidate_confirm(app, make_user):
    """The user's own example, using this codebase's real disambiguation
    mechanism: "I found [an email address]" pending, then "what meetings do
    I have today?" -- must answer directly, not ask the user to confirm
    the email first."""
    user = make_user()
    _person(user, display_name="Shaik Tajuddin", names=["Taj"], emails=["taj.shaik@cortexcraft.ai"])

    turn1 = collect_service.collect(user, app.config, "invite Taj tomorrow at 4pm", state={})
    assert turn1["reply"] == "attendee_confirm"

    turn2 = collect_service.collect(user, app.config, "what meetings do I have today?", turn1["state"])
    assert turn2.get("reply") != "attendee_confirm"
    assert turn2["matched"] is True
    assert turn2["tool"] == "calendar_list_events"


def test_unrelated_question_interrupts_a_multi_candidate_confirm(app, make_user):
    """The user's exact example: "I found multiple email addresses" pending,
    then "What meetings do I have today?" -> show today's meetings, do not
    ask the user to choose an email address."""
    user = make_user()
    _person(user, display_name="Shaik Tajuddin", names=["Taj"], emails=["taj.shaik@cortexcraft.ai"])
    _person(user, display_name="Taj Events", emails=["taj@events.com"])

    turn1 = collect_service.collect(user, app.config, "invite Taj to a meeting tomorrow at 5pm", state={})
    assert turn1["reply"] == "attendee_confirm"
    assert "1. " in turn1["message"] and "2. " in turn1["message"]

    turn2 = collect_service.collect(user, app.config, "What meetings do I have today?", turn1["state"])
    assert turn2.get("reply") != "attendee_confirm"
    assert turn2["matched"] is True
    assert turn2["tool"] == "calendar_list_events"


def test_maps_prompt_interrupts_pending_attendee_confirm(app, make_user, monkeypatch):
    """Regression (QA MAP-001 / single-conversation bleed): Meet attendee
    confirm pending, then a Maps reverse-geocode ask must answer Maps — never
    re-surface the Jagan confirm."""
    user = make_user()
    _person(user, display_name="Jagadheeswaran Ponnusamy", names=["Jagan"],
            emails=["jagan.pon@cortexcraft.ai"])

    turn1 = collect_service.collect(
        user, app.config,
        "Schedule a TALO sync with Jagan tomorrow at 2 PM and add a Google Meet link.",
        state={}, now=NOW,
    )
    assert turn1["reply"] == "attendee_confirm"

    turn2 = collect_service.collect(
        user, app.config,
        "What address is at latitude 12.9716 and longitude 77.5946?",
        turn1["state"], now=NOW,
    )
    assert turn2.get("reply") != "attendee_confirm"
    assert "Jagan" not in (turn2.get("message") or "")
    assert turn2.get("tool") == "maps_reverse_geocode"
    assert turn2.get("matched") is True
    assert turn2.get("complete") is True
    loc = (turn2.get("payload") or turn2.get("collected") or {}).get("location") or ""
    assert "12.9716" in str(loc)


def test_yes_still_confirms_after_the_fix(app, make_user):
    """Regression: a recognized confirm reply must be completely unaffected."""
    user = make_user()
    _person(user, display_name="Shaik Tajuddin", names=["Taj"], emails=["taj.shaik@cortexcraft.ai"])

    turn1 = collect_service.collect(user, app.config, "invite Taj tomorrow at 4pm", state={})
    turn2 = collect_service.collect(user, app.config, "yes", turn1["state"])
    assert turn2.get("reply") != "attendee_confirm"
    assert turn2["collected"]["attendees"] == ["taj.shaik@cortexcraft.ai"]


def test_number_still_selects_after_the_fix(app, make_user):
    user = make_user()
    _person(user, display_name="Shaik Tajuddin", names=["Taj"], emails=["taj.shaik@cortexcraft.ai"])
    _person(user, display_name="Taj Events", emails=["taj@events.com"])

    turn1 = collect_service.collect(user, app.config, "invite Taj to a meeting tomorrow at 5pm", state={})
    turn2 = collect_service.collect(user, app.config, "2", turn1["state"])
    assert turn2.get("reply") != "attendee_confirm"
    assert turn2["collected"]["attendees"] == ["taj@events.com"]


def test_genuine_gibberish_still_reasks_the_same_prompt(app, make_user):
    """Regression: text that is neither a recognized answer NOR a real,
    differently-classified intent still re-asks -- only a genuinely
    recognizable new intent bypasses the pending question."""
    user = make_user()
    _person(user, display_name="Shaik Tajuddin", names=["Taj"], emails=["taj.shaik@cortexcraft.ai"])

    turn1 = collect_service.collect(user, app.config, "invite Taj tomorrow at 4pm", state={})
    turn2 = collect_service.collect(user, app.config, "what do you mean by that", turn1["state"])
    assert turn2["reply"] == "attendee_confirm"
    assert turn2["message"] == turn1["message"]


# --- pending_provider (already correct; regression/documentation coverage) --

def _grant(user, provider, service_key, account_id):
    scopes = scope_registry.scopes_for(service_key)
    return ConnectedAccount(
        user_id=str(user.id), provider=provider, provider_account_id=account_id,
        granted_scopes=list(scopes), connection_status="active",
        encrypted_refresh_token=crypto.encrypt("rt"),
    ).save()


def test_unrelated_question_interrupts_a_pending_provider_clarification(app, make_user):
    user = make_user()
    _grant(user, "google", "calendar", user.google_subject_id)
    _grant(user, "microsoft", "outlook_calendar", "ms-oid-1")

    turn1 = collect_service.collect(user, app.config, "add an event tomorrow at 5pm", state={})
    assert turn1["reply"] == "clarify_provider"

    turn2 = collect_service.collect(user, app.config, "what's the weather tomorrow?", turn1["state"])
    assert turn2.get("reply") != "clarify_provider"
