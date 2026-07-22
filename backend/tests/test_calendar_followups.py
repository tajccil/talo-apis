"""Calendar follow-up orchestration: event context survives creation, bare
follow-ups update the SAME event (never a new create), attendee removal works,
contacts aggregate across sources, and a paused write resumes after an
interrupting read.

Covers the reported acceptance conversation end-to-end plus the unit-level
decisions (create-vs-update classification, confident-match auto-add, fuzzy
matching, and the no-fabrication guarantee). LLM assist is off (TestConfig), so
these exercise the deterministic paths.
"""
from __future__ import annotations

from datetime import datetime

from app.automation import attendee_resolution as ar
from app.automation import collect_service, event_resolution
from app.integrations.core import scope_registry
from app.integrations.google.calendar_connector import CalendarConnector
from app.integrations.google.contacts_connector import ContactsConnector
from app.integrations.google.meet_connector import MeetConnector
from app.models.conversation import Conversation
from app.models.person import Person
from app.services import sender_resolution_service as srs

NOW = datetime(2026, 7, 19, 9, 0)


def _person(user, **kw):
    d = {"user_id": str(user.id), "status": "active"}
    d.update(kw)
    return Person(**d).save()


class _Exec:
    def __init__(self, d): self._d = d
    def execute(self): return self._d


def _wire_calendar(monkeypatch, store, log):
    """A fake Google Calendar + Meet service capturing insert/patch/get."""
    class _Events:
        def get(self, calendarId=None, eventId=None):
            return _Exec(store.get(eventId, {"id": eventId, "attendees": []}))

        def patch(self, calendarId=None, eventId=None, body=None, sendUpdates=None):
            log.append(("patch", eventId, body))
            store.setdefault(eventId, {"id": eventId}).update(body)
            return _Exec({"id": eventId, "summary": body.get("summary") or "Meeting",
                          "htmlLink": "http://x", "attendees": body.get("attendees")})

        def insert(self, calendarId=None, body=None, sendUpdates=None, conferenceDataVersion=None):
            log.append(("insert", body))
            store["evt-created"] = {"id": "evt-created", **(body or {})}
            return _Exec({"id": "evt-created", "summary": body.get("summary"),
                          "htmlLink": "http://x", "start": body.get("start"),
                          "end": body.get("end"), "attendees": body.get("attendees")})

        def list(self, **kw):
            return _Exec({"items": list(store.values())})

    class Svc:
        def events(self): return _Events()

    monkeypatch.setattr(CalendarConnector, "_service", lambda self: Svc())
    monkeypatch.setattr(MeetConnector, "_service", lambda self: Svc())


def _emails(body):
    return [a.get("email") for a in (body.get("attendees") or [])]


# ======================================================================
# The reported acceptance conversation, end-to-end (state carried forward)
# ======================================================================

def test_acceptance_conversation_never_creates_a_second_event(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar") + scope_registry.scopes_for("meet"))
    _person(user, display_name="Shruthi Maleyur", emails=["shruthi@x.com"])
    _person(user, display_name="Jagan Rao", emails=["jagan@x.com"])
    store, log = {}, []
    _wire_calendar(monkeypatch, store, log)

    state = {}

    def step(msg):
        nonlocal state
        r = collect_service.collect(user, app.config, msg, state=state, now=NOW)
        state = r.get("state", state)
        return r

    r = step("Create a meeting with Shruthi tomorrow at 4 PM")
    # First add of a person confirms once (safety); the title is inferred so the
    # only thing left after confirming is the duration.
    assert r["reply"] == "attendee_confirm" and "Shruthi" in r["message"], r
    r = step("yes")
    assert r.get("executed") is not True  # now needs the duration
    r = step("2 hours")
    assert r.get("executed") is True, r

    r = step("Add Jagan")
    assert r.get("executed") is True and r.get("tool") == "calendar_update_event", r
    r = step("Invite Shruthi")
    assert r.get("executed") is True and r.get("tool") == "calendar_update_event", r
    r = step("Move it to 5 PM")
    assert r.get("tool") == "calendar_update_event", r

    inserts = [e for e in log if e[0] == "insert"]
    assert len(inserts) == 1, f"exactly one event should ever be created, got {len(inserts)}"
    # Jagan ended up on the ONE created event.
    add_patches = [e for e in log if e[0] == "patch"]
    assert any("jagan@x.com" in _emails(e[2]) for e in add_patches)
    assert all(e[1] == "evt-created" for e in add_patches)


# ======================================================================
# #1 Event context survives even when the client drops `state`
# ======================================================================

def test_follow_up_resolves_after_client_drops_state(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar") + scope_registry.scopes_for("meet"))
    _person(user, display_name="Jagan Rao", emails=["jagan@x.com"])
    store, log = {}, []
    _wire_calendar(monkeypatch, store, log)
    cid = str(Conversation(user_id=str(user.id)).save().id)

    # A completed create (title asked, then given) so an event is stored.
    r = collect_service.collect(user, app.config, "Create an event tomorrow at 4 PM for 1 hour",
                                state={}, now=NOW, conversation_id=cid)
    r = collect_service.collect(user, app.config, "Team Sync",
                                state=r["state"], now=NOW, conversation_id=cid)
    assert r.get("executed") is True, r

    # Client sends NO state — server-side calendar_context must restore the event.
    r = collect_service.collect(user, app.config, "Add Jagan", state={}, now=NOW, conversation_id=cid)
    assert r.get("executed") is True and r.get("tool") == "calendar_update_event", r
    assert not [e for e in log if e[0] == "insert"][1:], "must not create a second event"
    assert any("jagan@x.com" in _emails(e[2]) for e in log if e[0] == "patch")


# ======================================================================
# #2 Create-vs-update classification for bare follow-ups
# ======================================================================

def _ctx_with_event(provider="google"):
    ctx: dict = {}
    event_resolution.remember_event(ctx, "last_created_event", {
        "id": "evt1", "summary": "Meeting", "calendar_id": "primary", "provider": provider,
        "attendees": ["nidhi@x.com", "jagan@x.com"],
    })
    return ctx


def test_bare_follow_ups_classify_as_update_when_event_in_context():
    ctx = _ctx_with_event()
    for msg in ("add jagan", "invite jagan", "add sruthi", "add jagan in the event", "invite harish"):
        fu = collect_service._follow_up_calendar_intent(msg, ctx)
        assert fu and fu["tool"] == "calendar_update_event" and fu["op"] == "add", msg
    fu = collect_service._follow_up_calendar_intent("remove nidhi", ctx)
    assert fu and fu["tool"] == "calendar_update_event" and fu["op"] == "remove"


def test_no_event_context_means_no_follow_up_override():
    # With nothing to modify, these fall back to normal routing (create).
    for msg in ("add jagan", "remove nidhi"):
        assert collect_service._follow_up_calendar_intent(msg, {}) is None, msg


def test_follow_up_never_swallows_a_genuine_new_event():
    ctx = _ctx_with_event()
    assert collect_service._follow_up_calendar_intent("add a meeting tomorrow", ctx) is None
    assert collect_service._follow_up_calendar_intent("invite Bob to a new call", ctx) is None


def test_follow_up_routes_to_the_events_own_provider():
    ctx = _ctx_with_event(provider="microsoft")
    fu = collect_service._follow_up_calendar_intent("add jagan", ctx)
    assert fu["tool"] == "outlook_calendar_update_event"


# ======================================================================
# #3 Confident single-match vs fuzzy/alias (auto-add gate)
# ======================================================================

def test_confident_match_only_for_exact_or_token():
    assert collect_service._is_confident_single_match("jagan", {"name": "Jagan Rao", "email": "jagan@x.com"})
    assert collect_service._is_confident_single_match("shruthi", {"name": "Shruthi Maleyur", "email": "s@x.com"})
    assert collect_service._is_confident_single_match("bob@x.com", {"name": "Bob", "email": "bob@x.com"})
    # An ALIAS not present in the display name is NOT confident -> still confirms.
    assert not collect_service._is_confident_single_match("rizwan", {"name": "Jagan Pon", "email": "s@x.com"})
    # A fuzzy spelling is NOT confident either.
    assert not collect_service._is_confident_single_match("sruthi", {"name": "Shruthi Maleyur", "email": "s@x.com"})


# ======================================================================
# #4 Remove-attendee executes against the roster; unknown name is reported
# ======================================================================

def test_remove_attendee_patches_out_the_named_guest(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    store = {"evt1": {"id": "evt1", "summary": "Meeting", "attendees": [
        {"email": "nidhi@x.com", "responseStatus": "accepted"},
        {"email": "jagan@x.com", "responseStatus": "accepted"}]}}
    log = []
    _wire_calendar(monkeypatch, store, log)
    state = {"intent": None, "collected": {}, "asked": [], "calendar_context": _ctx_with_event()}
    r = collect_service.collect(user, app.config, "remove nidhi", state=state, now=NOW)
    assert r.get("executed") is True and r.get("tool") == "calendar_update_event", r
    patch = next(e for e in log if e[0] == "patch")
    assert _emails(patch[2]) == ["jagan@x.com"]  # nidhi removed, jagan preserved


def test_remove_unknown_attendee_is_reported_not_fabricated(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    _wire_calendar(monkeypatch, {"evt1": {"id": "evt1", "attendees": []}}, [])
    state = {"intent": None, "collected": {}, "asked": [], "calendar_context": _ctx_with_event()}
    r = collect_service.collect(user, app.config, "remove bob", state=state, now=NOW)
    assert r.get("reply") == "attendee_not_on_event"
    assert "bob" in r["message"].lower()


# ======================================================================
# #4 Fuzzy name matching (spelling variants) and #5 no fabrication
# ======================================================================

def test_fuzzy_name_variants_match():
    for variant in ("Sruthi", "Shruti", "Shruthi", "Shruthi Maleyur"):
        assert srs._matches_hint(srs._norm(variant), ["Shruthi Maleyur"], ["shruthi@x.com"]), variant


def test_never_fabricates_an_email_when_no_candidate(monkeypatch):
    # Zero candidates -> ask for the address, never invent one.
    monkeypatch.setattr(ar, "resolve_person_candidates", lambda u, h, **k: [])
    assert ar.resolve_hint(object(), "Zzyzx") == {"status": ar.NEEDS_EMAIL}
    prompt = ar.build_email_prompt("Zzyzx")
    assert "@" not in prompt.replace("email", "")  # no fabricated address in the ask


# ======================================================================
# #6 Contacts list aggregates Google + Person DB (calendar/email/contacts)
# ======================================================================

def test_contacts_list_aggregates_and_dedupes(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("contacts"))
    # Person DB carries someone only seen as a past calendar attendee / sender.
    _person(user, display_name="Nidhi K", emails=["nidhi@x.com"])
    # Google Contacts carries a saved contact + a DUP of the Person-DB one.
    monkeypatch.setattr(ContactsConnector, "execute_read_action", lambda s, a, p=None: {
        "contacts": [
            {"display_name": "Harish R", "email": "harish@x.com"},
            {"display_name": "Nidhi K", "email": "nidhi@x.com"},  # duplicate address
        ], "count": 2})
    r = collect_service.collect(user, app.config, "show my contacts", state={}, now=NOW)
    assert r["reply"] == "contacts_list", r
    assert "harish@x.com" in r["message"] and "nidhi@x.com" in r["message"]
    assert r["message"].lower().count("nidhi@x.com") == 1  # deduped
    assert r["result"]["count"] == 2


# ======================================================================
# #7 A paused write resumes after an interrupting read
# ======================================================================

def test_interrupting_read_then_resume(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar") + scope_registry.scopes_for("meet"))
    store, log = {}, []
    _wire_calendar(monkeypatch, store, log)
    cid = str(Conversation(user_id=str(user.id)).save().id)

    state = {}
    # Start a create that will pause for the duration.
    r = collect_service.collect(user, app.config, "Create a meeting tomorrow at 4 PM",
                                state=state, now=NOW, conversation_id=cid)
    state = r["state"]
    assert r.get("executed") is not True
    # Interrupt with a read — must be answered, not discarded.
    r = collect_service.collect(user, app.config, "What do I have tomorrow?",
                                state=state, now=NOW, conversation_id=cid)
    assert r.get("executed") is not True
    # A bare answer now auto-resumes the paused create and completes it.
    r = collect_service.collect(user, app.config, "2 hours", state={}, now=NOW, conversation_id=cid)
    assert r.get("executed") is True, r
    assert len([e for e in log if e[0] == "insert"]) == 1
