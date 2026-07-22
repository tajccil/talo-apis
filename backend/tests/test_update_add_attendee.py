"""Add an attendee to an EXISTING event and PATCH Google Calendar.

The bug: "Add Rizwan to that meeting" used to be misrouted to a *create*, drop
"that meeting", and never resolve/patch. It must now resolve the contact
(confirming when several match), then `events.patch` the existing event with the
new attendee MERGED onto the current guest list, refresh, and update state — the
flow never stops after contact selection and never creates a new event.

Scope: attendee ADD only (removal is a separate follow-up). Deterministic path
(LLM off) plus one LLM-classification-mocked case.
"""
from __future__ import annotations

from datetime import datetime

from app.automation import calendar_flow, collect_service, event_resolution
from app.automation import slot_filler
from app.integrations.core import scope_registry
from app.integrations.google.calendar_connector import CalendarConnector
from app.models.person import Person

NOW = datetime(2026, 7, 19, 9, 0)


def _person(user, **kw):
    d = {"user_id": str(user.id), "status": "active"}
    d.update(kw)
    return Person(**d).save()


def _seed_event(attendees=("jagan.pon@cortexcraft.ai",)):
    ctx: dict = {}
    event_resolution.remember_event(ctx, "last_created_event", {
        "id": "evt123", "summary": "Meeting", "start": "2026-07-20T20:00:00",
        "end": "2026-07-20T21:00:00", "calendar_id": "primary", "provider": "google",
    })
    # The event as Google currently holds it (its guest list lives here).
    store = {"evt123": {
        "id": "evt123", "summary": "Meeting",
        "start": {"dateTime": "2026-07-20T20:00:00"},
        "end": {"dateTime": "2026-07-20T21:00:00"},
        "attendees": [{"email": e, "responseStatus": "accepted"} for e in attendees],
    }}
    return ctx, store


class _Exec:
    def __init__(self, data):
        self._data = data

    def execute(self):
        return self._data


class _FakeEvents:
    def __init__(self, store, patched, inserted):
        self._store = store
        self._patched = patched
        self._inserted = inserted

    def get(self, calendarId=None, eventId=None):
        return _Exec(self._store[eventId])

    def patch(self, calendarId=None, eventId=None, body=None, sendUpdates=None):
        self._patched.append({"event_id": eventId, "body": body, "sendUpdates": sendUpdates})
        # Echo the patched roster back, like Google does.
        return _Exec({
            "id": eventId,
            "summary": body.get("summary") or self._store.get(eventId, {}).get("summary"),
            "htmlLink": "http://x",
            "attendees": body.get("attendees") or self._store.get(eventId, {}).get("attendees"),
        })

    def insert(self, **kwargs):  # a create should NEVER happen for an add-attendee
        self._inserted.append(kwargs)
        return _Exec({"id": "NEW", "summary": "NEW"})

    def list(self, **kwargs):  # live search fallback (should be rare — memory wins)
        return _Exec({"items": list(self._store.values())})


def _wire(monkeypatch, user, store, patched, inserted):
    class Svc:
        def events(self):
            return _FakeEvents(store, patched, inserted)
    monkeypatch.setattr(CalendarConnector, "_service", lambda self: Svc())


def _emails_in(body):
    return [a["email"] for a in (body.get("attendees") or [])]


# ---------------- end-to-end: single-contact add ----------------

def test_add_attendee_single_match_confirms_then_patches(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    _person(user, display_name="Jagan Pon", names=["Rizwan"], emails=["sheikrizwansr@gmail.com"])
    ctx, store = _seed_event()
    patched: list = []
    inserted: list = []
    _wire(monkeypatch, user, store, patched, inserted)

    state = {"intent": None, "collected": {}, "asked": [], "calendar_context": ctx}
    r1 = collect_service.collect(user, app.config, "Add Rizwan to that meeting", state=state, now=NOW)
    assert r1["reply"] == "attendee_confirm", r1
    assert "sheikrizwansr@gmail.com" in r1["message"]
    # The event was pinned BEFORE the confirm so the pick lands on it.
    assert r1["state"]["collected"]["event_id"] == "evt123"

    r2 = collect_service.collect(user, app.config, "yes", state=r1["state"], now=NOW)
    assert r2.get("executed") is True, r2
    # PATCHed the existing event, never inserted a new one.
    assert not inserted
    assert len(patched) == 1 and patched[0]["event_id"] == "evt123"
    # Merged: existing Jagan preserved + new Rizwan added.
    emails = _emails_in(patched[0]["body"])
    assert "jagan.pon@cortexcraft.ai" in emails and "sheikrizwansr@gmail.com" in emails
    # The event was not renamed to "Rizwan"/"that meeting".
    assert patched[0]["body"].get("summary") in (None, "Meeting")
    # Success card + memory carry the merged roster.
    guests = r2["success"]["guests"]
    assert "jagan.pon@cortexcraft.ai" in guests and "sheikrizwansr@gmail.com" in guests
    upd = r2["state"]["calendar_context"]["last_updated_event"]
    assert upd["id"] == "evt123"
    assert "sheikrizwansr@gmail.com" in (upd.get("attendees") or [])


def test_add_attendee_multi_match_pick_then_patches(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    _person(user, display_name="Rizwan A", names=["Rizwan"], emails=["rizwan.a@work.com"])
    _person(user, display_name="Rizwan Sheik", names=["Rizwan"], emails=["sheikrizwansr@gmail.com"])
    ctx, store = _seed_event()
    patched: list = []
    inserted: list = []
    _wire(monkeypatch, user, store, patched, inserted)

    state = {"intent": None, "collected": {}, "asked": [], "calendar_context": ctx}
    r1 = collect_service.collect(user, app.config, "Add Rizwan to that meeting", state=state, now=NOW)
    assert r1["reply"] == "attendee_confirm"
    assert "1. Rizwan A — rizwan.a@work.com" in r1["message"]
    assert "2. Rizwan Sheik — sheikrizwansr@gmail.com" in r1["message"]

    r2 = collect_service.collect(user, app.config, "the second one", state=r1["state"], now=NOW)
    assert r2.get("executed") is True, r2
    assert not inserted and len(patched) == 1
    assert "sheikrizwansr@gmail.com" in _emails_in(patched[0]["body"])


def test_literal_email_add_needs_no_confirm(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    ctx, store = _seed_event()
    patched: list = []
    inserted: list = []
    _wire(monkeypatch, user, store, patched, inserted)

    state = {"intent": None, "collected": {}, "asked": [], "calendar_context": ctx}
    r = collect_service.collect(
        user, app.config, "add bob@example.com to that meeting", state=state, now=NOW,
    )
    assert r.get("executed") is True, r
    assert not inserted and len(patched) == 1
    assert "bob@example.com" in _emails_in(patched[0]["body"])
    assert "jagan.pon@cortexcraft.ai" in _emails_in(patched[0]["body"])


def test_follow_up_operates_on_the_updated_event(app, make_user, connect_account, monkeypatch):
    """After the add, "change the time" must resolve the SAME event (no re-ask)."""
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    _person(user, display_name="Jagan Pon", names=["Rizwan"], emails=["sheikrizwansr@gmail.com"])
    ctx, store = _seed_event()
    patched: list = []
    inserted: list = []
    _wire(monkeypatch, user, store, patched, inserted)

    state = {"intent": None, "collected": {}, "asked": [], "calendar_context": ctx}
    r1 = collect_service.collect(user, app.config, "Add Rizwan to that meeting", state=state, now=NOW)
    r2 = collect_service.collect(user, app.config, "yes", state=r1["state"], now=NOW)
    assert r2.get("executed") is True

    r3 = collect_service.collect(user, app.config, "move it to 4pm", state=r2["state"], now=NOW)
    # Resolved the remembered event and patched it — never asked "which event?".
    assert r3.get("reply") != "event_selection"
    assert any(p["event_id"] == "evt123" for p in patched)
    # A plain time move must NOT re-send the attendee list (which would re-notify
    # every guest with sendUpdates="all") — only the add turn carries attendees.
    move_patch = patched[-1]
    assert "attendees" not in move_patch["body"]


# ---------------- routing discriminator ----------------

def test_routing_add_person_to_existing_event_is_update():
    # A named person (or literal email) + "to the/that <event-noun>". A bare
    # pronoun ("include her in this meeting") can't be resolved deterministically
    # and is left to the LLM path.
    for m in ("Add Rizwan to that meeting", "add Bob to the 3pm meeting",
              "Add Bob to the meeting with the team", "add bob@x.com to that meeting"):
        assert calendar_flow.classify_calendar_intent(m) == "calendar_update_event", m


def test_routing_create_and_move_are_unchanged():
    assert calendar_flow.classify_calendar_intent("add a meeting") == "calendar_create_event"
    assert calendar_flow.classify_calendar_intent("schedule a meeting tomorrow at 4") == "calendar_create_event"
    assert calendar_flow.classify_calendar_intent("invite Taj to a meeting tomorrow at 5pm") == "calendar_create_event"
    assert calendar_flow.classify_calendar_intent("move the meeting to 4pm") == "calendar_update_event"


# ---------------- connector unit: merge / dedupe / never-drop ----------------

def _conn(monkeypatch, make_user, connect_account, store):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    conn = CalendarConnector(user)
    patched: list = []

    class Svc:
        def events(self):
            return _FakeEvents(store, patched, [])
    monkeypatch.setattr(CalendarConnector, "_service", lambda self: Svc())
    return conn, patched


def test_connector_merges_and_preserves_response_status(app, make_user, connect_account, monkeypatch):
    store = {"e1": {"id": "e1", "summary": "Sync",
                    "attendees": [{"email": "a@x.com", "responseStatus": "accepted"}]}}
    conn, patched = _conn(monkeypatch, make_user, connect_account, store)
    res = conn.execute_update_event({
        "event_id": "e1", "calendar_id": "primary",
        "attendees": ["b@x.com"], "attendees_mode": "add",
    })
    body_att = patched[0]["body"]["attendees"]
    assert {a["email"] for a in body_att} == {"a@x.com", "b@x.com"}
    # existing attendee keeps its RSVP
    assert any(a["email"] == "a@x.com" and a.get("responseStatus") == "accepted" for a in body_att)
    assert set(res["attendees"]) == {"a@x.com", "b@x.com"}


def test_connector_dedupes_an_already_invited_attendee(app, make_user, connect_account, monkeypatch):
    store = {"e1": {"id": "e1", "summary": "Sync",
                    "attendees": [{"email": "a@x.com", "responseStatus": "accepted"}]}}
    conn, patched = _conn(monkeypatch, make_user, connect_account, store)
    conn.execute_update_event({
        "event_id": "e1", "calendar_id": "primary",
        "attendees": ["A@x.com"], "attendees_mode": "add",  # same email, different case
    })
    assert len(patched[0]["body"]["attendees"]) == 1


def test_connector_never_drops_roster_on_read_failure(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    conn = CalendarConnector(user)
    patched: list = []

    class BoomEvents:
        def get(self, calendarId=None, eventId=None):
            raise RuntimeError("google down")

        def patch(self, calendarId=None, eventId=None, body=None, sendUpdates=None):
            patched.append(body)
            return _Exec({"id": eventId, "summary": "Sync", "htmlLink": "x", "attendees": []})

    class Svc:
        def events(self):
            return BoomEvents()
    monkeypatch.setattr(CalendarConnector, "_service", lambda self: Svc())

    conn.execute_update_event({
        "event_id": "e1", "calendar_id": "primary",
        "attendees": ["b@x.com"], "attendees_mode": "add",
    })
    # The read failed, so the attendee change is dropped entirely — a PATCH that
    # replaced the roster with only {b} would silently un-invite everyone else.
    assert "attendees" not in patched[0]


# ---------------- create-flow title defect ----------------

def test_create_continues_and_completes_after_contact_confirm(app, make_user):
    """The create side of the acceptance criteria: confirming the contact must
    NOT stop the flow — the meeting completes with the resolved attendee."""
    user = make_user()  # unconnected: collect returns the completed payload
    _person(user, display_name="Jagan Pon", names=["Jagan"], emails=["jagan.pon@cortexcraft.ai"])
    r1 = collect_service.collect(
        user, app.config, "Create a meeting tomorrow from 8 to 9 with Jagan", state={}, now=NOW,
    )
    assert r1["reply"] == "attendee_confirm"
    r2 = collect_service.collect(user, app.config, "Yes", state=r1["state"], now=NOW)
    # Never stops after the pick — it completes with the resolved attendee.
    assert r2.get("complete") is True, r2
    assert r2["payload"]["attendees"] == ["jagan.pon@cortexcraft.ai"]


# ---------------- LLM-classification-mocked path ----------------

def test_add_attendee_with_llm_assist_enabled(app, make_user, connect_account, monkeypatch):
    """With the LLM assist ON (route + extract_fields mocked, as in production the
    Gemini path drives classification/extraction), the same confirm -> patch ->
    merge path runs — proving the fix isn't specific to the deterministic path."""
    from app.automation import llm_extractor

    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    _person(user, display_name="Jagan Pon", names=["Rizwan"], emails=["sheikrizwansr@gmail.com"])
    ctx, store = _seed_event()
    patched: list = []
    inserted: list = []
    _wire(monkeypatch, user, store, patched, inserted)

    monkeypatch.setitem(app.config, "LLM_ASSIST_ENABLED", True)
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "k")
    monkeypatch.setattr(llm_extractor, "is_enabled", lambda cfg: True)
    monkeypatch.setattr(llm_extractor, "route", lambda *a, **k: {"tool": "calendar_update_event"})
    monkeypatch.setattr(llm_extractor, "extract_fields", lambda *a, **k: {})

    state = {"intent": None, "collected": {}, "asked": [], "calendar_context": ctx}
    r1 = collect_service.collect(user, app.config, "Add Rizwan to that meeting", state=state, now=NOW)
    assert r1["reply"] == "attendee_confirm", r1
    r2 = collect_service.collect(user, app.config, "yes", state=r1["state"], now=NOW)
    assert r2.get("executed") is True and not inserted
    assert "sheikrizwansr@gmail.com" in _emails_in(patched[0]["body"])
