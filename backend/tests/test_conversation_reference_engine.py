"""Reference-aware conversation-engine behaviour for calendar CRUD.

These encode the DESIRED behaviour for the six requested fixes. Written first
(test-first) so the suite tells us which are genuinely broken vs already handled
before any source changes. Shared-engine behaviour -- no phrase-specific hacks.
"""
from __future__ import annotations

from datetime import datetime

from app.automation import collect_service, event_resolution, slot_filler
from app.automation import attendee_resolution as ar
from app.integrations.core import scope_registry
from app.integrations.google.calendar_connector import CalendarConnector
from app.models.person import Person

NOW = datetime(2026, 7, 19, 9, 0)


# ---------- harness (mirrors test_update_add_attendee) ----------

def _person(user, **kw):
    d = {"user_id": str(user.id), "status": "active"}
    d.update(kw)
    return Person(**d).save()


def _seed_event(attendees=("jagan@x.com",)):
    ctx: dict = {}
    event_resolution.remember_event(ctx, "last_created_event", {
        "id": "evt123", "summary": "Sprint Planning", "start": "2026-07-20T20:00:00",
        "end": "2026-07-20T21:00:00", "calendar_id": "primary", "provider": "google",
    })
    store = {"evt123": {
        "id": "evt123", "summary": "Sprint Planning",
        "start": {"dateTime": "2026-07-20T20:00:00"},
        "end": {"dateTime": "2026-07-20T21:00:00"},
        "attendees": [{"email": e, "responseStatus": "accepted"} for e in attendees],
    }}
    return ctx, store


class _Exec:
    def __init__(self, data): self._data = data
    def execute(self): return self._data


def _wire(monkeypatch, store, patched, inserted):
    class _Events:
        def get(self, calendarId=None, eventId=None):
            return _Exec(store.get(eventId, {"id": eventId, "summary": "Sprint Planning"}))

        def patch(self, calendarId=None, eventId=None, body=None, sendUpdates=None):
            patched.append({"event_id": eventId, "body": body})
            return _Exec({"id": eventId, "summary": body.get("summary") or "Sprint Planning",
                          "htmlLink": "http://x", "attendees": body.get("attendees")})

        def insert(self, **kw):
            inserted.append(kw)
            return _Exec({"id": "NEW", "summary": "NEW"})

        def list(self, **kw):
            return _Exec({"items": list(store.values())})

    class Svc:
        def events(self): return _Events()

    monkeypatch.setattr(CalendarConnector, "_service", lambda self: Svc())


# ============================================================
# #4 + #5: filler words / generic requests never become titles
# ============================================================

def test_filler_words_are_never_titles():
    for word in ["okay", "try", "please", "sorry", "actually", "hey", "hi", "well", "hmm"]:
        assert slot_filler.extract_title(word, asking_title=True) is None, word


def test_filler_prefix_is_stripped_but_real_title_survives():
    # Leading filler is dropped; the actual content is kept (not mid-value deletion).
    assert slot_filler.extract_title("please review Q3", asking_title=True) == "Review Q3"


def test_generic_create_requests_have_no_title():
    for msg in ["create a calendar", "create an event", "create a meeting",
                "new event", "add a calendar event"]:
        assert slot_filler.extract_title(msg, asking_title=False) is None, msg


def test_named_create_still_extracts_the_title():
    assert slot_filler.extract_title(
        "create a calendar event called client meeting", asking_title=False) == "Client meeting"


# ============================================================
# #1 + trap: reference determiners resolve; bare nouns create fresh
# ============================================================

def test_previous_event_reference_is_recognized():
    # Pass a non-empty (mis-extracted) title so this exercises the regex, not the
    # empty-title short-circuit -- the message itself must be recognized.
    for phrase in ["update my previous event", "reschedule my last meeting",
                   "change the calendar we created", "add Bob to the meeting we set up",
                   "move that event", "delete it"]:
        assert event_resolution.references_context(phrase, "Something") is True, phrase


def test_create_a_calendar_event_does_not_reference_a_prior_event():
    # The trap: "create a calendar event" must NOT be read as pointing at a prior
    # event, or a fresh create would hijack the last-created one.
    assert event_resolution.references_context("create a calendar event tomorrow at 4pm",
                                               "create a calendar event") is False


def test_update_previous_event_resolves_by_id_not_title(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    ctx, store = _seed_event()
    patched, inserted = [], []
    _wire(monkeypatch, store, patched, inserted)

    state = {"intent": None, "collected": {}, "asked": [], "calendar_context": ctx}
    r = collect_service.collect(user, app.config, "update my previous event to 5pm", state=state, now=NOW)
    # Resolves the remembered event by id and PATCHes it -- never creates a new
    # one, and never renames it to the reference word "Previous".
    assert not inserted, r
    assert len(patched) == 1 and patched[0]["event_id"] == "evt123", patched
    assert patched[0]["body"].get("summary") in (None, "Sprint Planning"), patched


# ============================================================
# #3: attendee selection updates last_person to the FINAL choice
# ============================================================

def test_changing_attendee_selection_updates_last_person(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    _person(user, display_name="Rizwan A", names=["Rizwan"], emails=["rizwan.a@work.com"])
    _person(user, display_name="Rizwan Sheik", names=["Rizwan"], emails=["sheikrizwansr@gmail.com"])
    ctx, store = _seed_event()
    patched, inserted = [], []
    _wire(monkeypatch, store, patched, inserted)

    state = {"intent": None, "collected": {}, "asked": [], "calendar_context": ctx}
    r1 = collect_service.collect(user, app.config, "Add Rizwan to that meeting", state=state, now=NOW)
    assert r1["reply"] == "attendee_confirm"

    r2 = collect_service.collect(user, app.config, "the second one", state=r1["state"], now=NOW)
    lp = r2["state"]["calendar_context"].get("last_person") or {}
    # last_person must reflect the SECOND candidate, name and email.
    assert lp.get("email") == "sheikrizwansr@gmail.com", lp
    assert lp.get("name") == "Rizwan Sheik", lp


# ============================================================
# #4: title inference from confirmed attendees when none given
# ============================================================

def test_title_inferred_from_attendee_when_missing():
    # When a create has attendees but no title, infer "Meeting with <name>".
    title = collect_service._infer_event_title({"attendees": ["rizwan@x.com"]},
                                               {"rizwan@x.com": "Rizwan"})
    assert title == "Meeting with Rizwan"


def test_title_inference_fires_end_to_end(app, make_user, connect_account, monkeypatch):
    """The wiring, not just the helper: a create that names a guest but no title
    completes with an inferred subject instead of stopping to ask for one."""
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    patched, inserted = [], []
    _wire(monkeypatch, {}, patched, inserted)

    state = {"intent": None, "collected": {}, "asked": [], "calendar_context": {}}
    r = collect_service.collect(
        user, app.config,
        "set up a meeting with alice@example.com tomorrow at 4pm for 1 hour",
        state=state, now=NOW,
    )
    coll = r.get("collected") or (r.get("state") or {}).get("collected") or {}
    # It must NOT stop to ask for a title, and must not have invented one from
    # request words -- the title is derived from the guest.
    assert coll.get("title") == "Meeting with Alice", r
    assert "title" not in (r.get("missing_fields") or [])
