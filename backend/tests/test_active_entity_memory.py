"""Active-entity memory extensions (additive — no new orchestrator).

Covers:
- seed event_id from conversation memory for contextual update/cancel
- ordinal pick from last_search_results
- last_contact after search for follow-up delete/update
"""
from __future__ import annotations

from datetime import datetime

from app.automation import calendar_flow, collect_service, event_resolution
from app.integrations.core import scope_registry

NOW = datetime(2026, 7, 23, 10, 0)


def test_seed_event_id_for_contextual_update():
    ctx = {}
    event_resolution.remember_event(ctx, "last_created_event", {
        "id": "evt-9", "summary": "Team Sync", "calendar_id": "primary",
    })
    out = calendar_flow.seed_from_calendar_context({}, ctx, "calendar_update_event")
    assert out["event_id"] == "evt-9"
    assert out["title"] == "Team Sync"


def test_seed_event_id_skips_named_different_event():
    ctx = {}
    event_resolution.remember_event(ctx, "last_created_event", {
        "id": "evt-9", "summary": "Team Sync", "calendar_id": "primary",
    })
    out = calendar_flow.seed_from_calendar_context(
        {"title": "Swimming"}, ctx, "calendar_cancel_event",
    )
    assert "event_id" not in out


def test_ordinal_selects_second_from_search_results():
    ctx = {
        "last_search_results": [
            {"id": "a", "summary": "Standup"},
            {"id": "b", "summary": "Backend Review"},
            {"id": "c", "summary": "1:1"},
        ],
    }
    picked = event_resolution.select_ordinal_from_search("the second one", ctx)
    assert picked["id"] == "b"
    assert ctx["last_selected_event"]["id"] == "b"
    assert event_resolution.is_bare_ordinal_pick("the second one")
    assert not event_resolution.is_bare_ordinal_pick("delete the second one")


def test_active_contact_name_from_pronoun():
    ctx = {"last_contact": {"name": "Shruthi Maleyur", "email": "s@x.com"}}
    assert collect_service._active_contact_name(ctx, "delete her") == "Shruthi Maleyur"
    assert collect_service._active_contact_name(ctx, "update her email") == "Shruthi Maleyur"
    # Different named person must not reuse active contact.
    assert collect_service._active_contact_name(ctx, "delete Rizwan") is None


def test_contacts_search_remembers_last_contact(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("contacts"))
    rows = [{
        "display_name": "Shruthi Maleyur", "email": "s@x.com", "emails": ["s@x.com"],
        "phone": "999", "phones": ["999"], "name": "Shruthi Maleyur",
    }]

    monkeypatch.setattr(
        collect_service, "_gather_contacts",
        lambda u: [{
            "name": "Shruthi Maleyur", "email": "s@x.com", "emails": ["s@x.com"],
            "phone": "999", "phones": ["999"], "given": "Shruthi", "family": "Maleyur",
            "nickname": "", "service": "contacts",
        }],
    )
    ctx: dict = {}
    out = collect_service._contacts_search_answer(
        user, "Shruthi", None, None, calendar_context=ctx,
    )
    assert out["result"]["count"] == 1
    assert ctx["last_contact"]["name"] == "Shruthi Maleyur"
    assert out.get("state", {}).get("calendar_context", {}).get("last_contact")


def test_bare_ordinal_pick_via_collect(app, make_user):
    user = make_user()
    state = {
        "calendar_context": {
            "last_search_results": [
                {"id": "a", "summary": "Standup", "calendar_id": "primary"},
                {"id": "b", "summary": "Backend Review", "calendar_id": "primary"},
            ],
        },
    }
    out = collect_service.collect(
        user, app.config, "the second one", state=state, now=NOW,
    )
    assert out["reply"] == "event_selected"
    assert "Backend Review" in out["message"]
    selected = (out.get("state") or {}).get("calendar_context", {}).get("last_selected_event")
    assert selected and selected.get("id") == "b"
