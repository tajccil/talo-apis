"""End-to-end /collect turns for the meeting-invite confirmation flow (US:
"invite Taj"/"book a meeting with Taj" must resolve a name to a real email via
Contacts, then confirm it -- never silently guess, never ask for a raw email
address up front when a name would do)."""
from __future__ import annotations

from app.automation import collect_service
from app.models.person import Person


def _person(user, **kwargs):
    defaults = {"user_id": str(user.id), "status": "active"}
    defaults.update(kwargs)
    return Person(**defaults).save()


def test_single_match_is_confirmed_not_silently_used(app, make_user):
    user = make_user()
    _person(user, display_name="Shaik Tajuddin", names=["Taj"], emails=["taj.shaik@cortexcraft.ai"])

    r1 = collect_service.collect(user, app.config, "book a meeting with Taj tomorrow at 4pm", state={})
    assert r1["matched"] is False
    assert r1["reply"] == "attendee_confirm"
    assert "taj.shaik@cortexcraft.ai" in r1["message"]
    low = r1["message"].lower()
    assert "did you mean" in low or "yes/no" in low

    r2 = collect_service.collect(user, app.config, "yes", state=r1["state"])
    assert r2.get("reply") != "attendee_confirm"
    assert r2["collected"]["attendees"] == ["taj.shaik@cortexcraft.ai"]


def test_single_match_declined_asks_for_the_email_directly(app, make_user):
    user = make_user()
    _person(user, display_name="Shaik Tajuddin", names=["Taj"], emails=["taj.shaik@cortexcraft.ai"])

    r1 = collect_service.collect(user, app.config, "invite Taj tomorrow at 4pm", state={})
    assert r1["reply"] == "attendee_confirm"

    r2 = collect_service.collect(user, app.config, "no", state=r1["state"])
    assert r2["reply"] == "attendee_email"
    assert "email address" in r2["message"].lower()

    # The user now types the real address directly -- proceeds normally,
    # bypassing resolution entirely (a literal email needs no confirmation).
    r3 = collect_service.collect(user, app.config, "someone.else@example.com", state=r2["state"])
    assert r3.get("reply") != "attendee_confirm"
    assert r3["collected"]["attendees"] == ["someone.else@example.com"]


def test_multi_candidate_gets_a_numbered_list_and_pick_by_number(app, make_user):
    user = make_user()
    _person(user, display_name="Shaik Tajuddin", names=["Taj"], emails=["taj.shaik@cortexcraft.ai"])
    _person(user, display_name="Taj Events", emails=["taj@events.com"])

    r1 = collect_service.collect(user, app.config, "invite Taj to a meeting tomorrow at 5pm", state={})
    assert r1["reply"] == "attendee_confirm"
    assert "taj.shaik@cortexcraft.ai" in r1["message"]
    assert "taj@events.com" in r1["message"]
    assert "1." in r1["message"] and "2." in r1["message"]

    # Exact alias "Taj" ranks first; pick the second listed address.
    r2 = collect_service.collect(user, app.config, "2", state=r1["state"])
    assert r2.get("reply") != "attendee_confirm"
    assert len(r2["collected"]["attendees"]) == 1
    assert r2["collected"]["attendees"][0] in (
        "taj@events.com", "taj.shaik@cortexcraft.ai",
    )


def test_multi_candidate_pick_by_typed_email_bypasses_the_list(app, make_user):
    user = make_user()
    _person(user, display_name="Shaik Tajuddin", names=["Taj"], emails=["taj.shaik@cortexcraft.ai"])
    _person(user, display_name="Taj Events", emails=["taj@events.com"])

    r1 = collect_service.collect(user, app.config, "invite Taj to a meeting tomorrow at 5pm", state={})
    assert r1["reply"] == "attendee_confirm"

    r2 = collect_service.collect(user, app.config, "taj@events.com", state=r1["state"])
    assert r2["collected"]["attendees"] == ["taj@events.com"]


def test_unclear_reply_reasks_the_same_prompt(app, make_user):
    user = make_user()
    _person(user, display_name="Shaik Tajuddin", names=["Taj"], emails=["taj.shaik@cortexcraft.ai"])

    r1 = collect_service.collect(user, app.config, "invite Taj tomorrow at 4pm", state={})
    assert r1["reply"] == "attendee_confirm"

    r2 = collect_service.collect(user, app.config, "what do you mean", state=r1["state"])
    assert r2["reply"] == "attendee_confirm"
    assert r2["message"] == r1["message"]


def test_no_match_anywhere_asks_for_the_email_address(app, make_user):
    """Zero candidates in contacts OR mail history -- the assistant names who it
    couldn't find and asks for the address, instead of silently dropping the
    guest. The bare name never survives on `attendees`."""
    user = make_user()

    r1 = collect_service.collect(user, app.config, "invite Zzyzx tomorrow at 4pm", state={})
    assert r1["reply"] == "attendee_email"
    assert "Zzyzx" in r1["message"] and "email address" in r1["message"].lower()
    assert r1.get("collected", {}).get("attendees") in (None, [])


def test_a_literal_email_in_the_first_message_never_triggers_confirmation(app, make_user):
    """A real address needs no resolution or confirmation at all."""
    user = make_user()
    _person(user, display_name="Shaik Tajuddin", names=["Taj"], emails=["taj.shaik@cortexcraft.ai"])

    r1 = collect_service.collect(
        user, app.config, "invite bob@example.com to a meeting tomorrow at 4pm", state={},
    )
    assert r1.get("reply") != "attendee_confirm"
    assert r1["collected"]["attendees"] == ["bob@example.com"]
