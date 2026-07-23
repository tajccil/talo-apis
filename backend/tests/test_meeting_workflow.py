"""Meeting workflow FSM + contact resolution orchestration tests."""
from __future__ import annotations

from datetime import datetime

from app.automation import attendee_resolution as ar
from app.automation import collect_service, meeting_workflow
from app.automation import intent_schemas
from app.models.person import Person
from app.services import sender_resolution_service as srs

NOW = datetime(2026, 7, 22, 12, 0)


def _person(user, **kwargs):
    defaults = {"user_id": str(user.id), "status": "active", "origin": "contact", "confidence": 0.95}
    defaults.update(kwargs)
    return Person(**defaults).save()


def test_derive_stages_for_meet_create():
    schema = intent_schemas.resolve("meet_create_meeting")
    assert meeting_workflow.derive_stage(schema, {}, {}) == meeting_workflow.STAGE_WAIT_TIME
    collected = {
        "title": "Sync", "startDate": "tomorrow", "startTime": "16:00", "duration": "30m",
    }
    assert meeting_workflow.derive_stage(schema, collected, {}) == meeting_workflow.STAGE_WAIT_INVITE
    collected["attendees"] = ["a@x.com"]
    assert meeting_workflow.derive_stage(schema, collected, {}) == meeting_workflow.STAGE_WAIT_INVITE
    collected["attendees_done"] = True
    assert meeting_workflow.derive_stage(schema, collected, {}) == meeting_workflow.STAGE_CREATE_EVENT
    ctx = {"pending_attendee_confirm": {"candidates": []}}
    assert (
        meeting_workflow.derive_stage(schema, collected, ctx)
        == meeting_workflow.STAGE_WAIT_CONTACT_SELECTION
    )


def test_protect_updates_keeps_title_and_time():
    collected = {
        "title": "Project sync", "startDate": "tomorrow", "startTime": "16:00",
    }
    updates = meeting_workflow.protect_updates(
        collected,
        {"title": "yes", "startTime": "7"},
        message="yes",
        stage=meeting_workflow.STAGE_WAIT_CONTACT_SELECTION,
    )
    assert "title" not in updates
    assert "startTime" not in updates


def test_skip_invite_phrases():
    for msg in ("no", "don't invite", "skip attendees", "no attendees", "just me"):
        assert meeting_workflow.is_skip_invite(msg), msg
    assert not meeting_workflow.is_skip_invite("invite Taj")


def test_skip_attendees_does_not_run_contact_search(app, make_user, monkeypatch):
    user = make_user()
    called = {"n": 0}

    def boom(*a, **k):
        called["n"] += 1
        raise AssertionError("contact resolution must not run on skip invite")

    monkeypatch.setattr(ar, "resolve_hint", boom)
    schema = intent_schemas.resolve("meet_create_meeting")
    state = {
        "intent": schema.intent,
        "collected": {
            "title": "Weekly sync",
            "startDate": "tomorrow",
            "startTime": "16:00",
            "duration": "30m",
        },
        "asked": ["attendees"],
        "calendar_context": {meeting_workflow.STAGE_KEY: meeting_workflow.STAGE_WAIT_INVITE},
    }
    out = collect_service.collect(user, app.config, "don't invite", state=state, now=NOW)
    assert called["n"] == 0
    assert out["collected"].get("attendees_skipped") is True
    assert out["collected"].get("attendees_done") is True


def test_high_confidence_prompt_did_you_mean():
    prompt = ar.build_prompt("Shruthi", [{
        "name": "Shruthi Maleyuru",
        "email": "shruthimaleyur@gmail.com",
        "score": 0.95,
    }])
    assert prompt.startswith("Did you mean Shruthi Maleyuru (shruthimaleyur@gmail.com)?")
    # Unscored single match keeps the classic confirm phrasing.
    classic = ar.build_prompt("Taj", [{
        "name": "Shaik Tajuddin", "email": "taj@x.com",
    }])
    assert "is this who you meant" in classic.lower()


def test_ordinal_seventh_and_take_the_7th():
    cands = [{"name": f"P{i}", "email": f"p{i}@x.com"} for i in range(7)]
    pending = {"candidates": cands}
    assert ar.interpret_reply("take the 7th one", pending)["email"] == "p6@x.com"
    assert ar.interpret_reply("7", pending)["email"] == "p6@x.com"
    assert ar.interpret_reply("seventh", pending)["email"] == "p6@x.com"


def test_candidates_capped_at_five(app, make_user):
    user = make_user()
    for i in range(8):
        _person(user, display_name=f"Taj Person {i}", names=["Taj"], emails=[f"taj{i}@x.com"])
    out = ar.resolve_hint(user, "Taj")
    assert out["status"] == ar.NEEDS_CONFIRM
    assert len(out["candidates"]) <= 5


def test_automated_and_list_addresses_filtered():
    assert srs._is_automated_address("noreply@acme.com")
    assert srs._is_automated_address("newsletter@shop.com")
    assert srs._is_automated_address("room@resource.calendar.google.com")
    assert not srs._is_automated_address("taj.shaik@cortexcraft.ai")


def test_meeting_create_clears_suggestions_and_skips_maps(app, make_user, monkeypatch):
    user = make_user()
    _person(user, display_name="Taj Shaik", names=["Taj"], emails=["taj@x.com"])

    def fake_run(u, tool, payload, confirmed=False):
        return {
            "mode": "write", "executed": True,
            "result": {"event_id": "ev1", "id": "ev1", "status": "created",
                       "title": payload.get("title")},
        }

    monkeypatch.setattr("app.automation.execution_policy.run", fake_run)

    def no_enrich(*a, **k):
        raise AssertionError("Maps/travel enrich must not run for meeting create")

    monkeypatch.setattr(
        "app.automation.destination_travel.enrich_after_calendar_write",
        no_enrich,
    )

    schema = intent_schemas.resolve("meet_create_meeting")
    out = collect_service._execute_write_now(
        user, schema,
        {"title": "Sync", "start": NOW.isoformat(), "attendees": ["taj@x.com"]},
        {"title": "Sync", "attendees": ["taj@x.com"], "attendees_done": True},
        {meeting_workflow.STAGE_KEY: meeting_workflow.STAGE_CREATE_EVENT},
    )
    assert out.get("executed") is True
    assert out.get("suggestions") == []
    assert out.get("travel") is None
    ctx = (out.get("state") or {}).get("calendar_context") or {}
    assert ctx.get(meeting_workflow.STAGE_KEY) == meeting_workflow.STAGE_DONE


def test_yes_no_digit_stay_on_workflow(app, make_user):
    user = make_user()
    _person(user, display_name="Shaik Tajuddin", names=["Taj"], emails=["taj@x.com"])
    _person(user, display_name="Taj Events", emails=["taj@events.com"])
    r1 = collect_service.collect(
        user, app.config, "invite Taj to a meeting tomorrow at 5pm for 30 minutes",
        state={}, now=NOW,
    )
    assert r1["reply"] == "attendee_confirm"
    title = (r1.get("collected") or r1.get("state", {}).get("collected") or {}).get("title")
    r2 = collect_service.collect(user, app.config, "2", state=r1["state"], now=NOW)
    collected = r2.get("collected") or (r2.get("state") or {}).get("collected") or {}
    assert collected.get("attendees")
    if title:
        assert collected.get("title") == title
