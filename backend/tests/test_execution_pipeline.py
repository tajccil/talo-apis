"""HITL write pipeline: collect returns a confirm preview; /approve (simulated
via ``_execute_write_now``) persists against the live service.

Uses a stateful in-memory fake of ``CalendarConnector._service`` so create → read
and create → delete/update round-trip against one store, mirroring real Google
Calendar behaviour (an event created in one turn is visible/removable the next).
"""
from __future__ import annotations

import pytest

from app.automation import collect_service, intent_schemas
from app.models import ConnectedAccount, User
from app.models.person import Person
from app.integrations.core import crypto
from app.integrations.core.base_connector import GoogleConnector

CAL_EVENTS = "https://www.googleapis.com/auth/calendar.events"
CAL_FULL = "https://www.googleapis.com/auth/calendar"


# --- stateful fake Google Calendar service ---------------------------------

class _Exec:
    def __init__(self, payload):
        self._payload = payload

    def execute(self):
        return self._payload


class _CalendarList:
    def list(self):
        return _Exec({"items": [{"id": "primary", "summary": "Primary", "primary": True}]})


class _FreeBusy:
    def query(self, body=None):
        ids = [i["id"] for i in (body or {}).get("items", [])] or ["primary"]
        return _Exec({"calendars": {i: {"busy": []} for i in ids}})


class FakeCalendar:
    """A tiny in-memory Google Calendar: insert/list/get/patch/delete against a
    dict, so a created event is really persisted and served back on later reads."""

    def __init__(self, events=None):
        self.store = {}
        self._seq = 0
        for e in events or []:
            self.store[e["id"]] = e

    # resource accessors
    def events(self):
        return self

    def calendarList(self):
        return _CalendarList()

    def freebusy(self):
        return _FreeBusy()

    # events() methods
    def list(self, calendarId="primary", timeMin=None, timeMax=None, q=None,
             maxResults=50, singleEvents=True, orderBy=None):
        items = [e for e in self.store.values() if e.get("status") != "cancelled"]
        if q:
            items = [e for e in items if q.lower() in (e.get("summary") or "").lower()]
        return _Exec({"items": items})

    def get(self, calendarId="primary", eventId=None):
        return _Exec(self.store.get(eventId, {"id": eventId}))

    def insert(self, calendarId="primary", body=None, conferenceDataVersion=0, sendUpdates=None):
        self._seq += 1
        eid = f"evt{self._seq}"
        ev = dict(body or {})
        ev["id"] = eid
        ev["htmlLink"] = f"https://calendar.google.com/{eid}"
        ev["status"] = "confirmed"
        if conferenceDataVersion:
            ev["hangoutLink"] = f"https://meet.google.com/{eid}"
        self.store[eid] = ev
        return _Exec(ev)

    def patch(self, calendarId="primary", eventId=None, body=None, sendUpdates=None):
        ev = self.store.setdefault(eventId, {"id": eventId})
        ev.update(body or {})
        return _Exec(ev)

    def delete(self, calendarId="primary", eventId=None, sendUpdates=None):
        self.store.pop(eventId, None)
        return _Exec({})


@pytest.fixture()
def fake_calendar(monkeypatch):
    # Patch at the GoogleConnector base so BOTH CalendarConnector and MeetConnector
    # (Meet is a calendar event + conferenceData) share one in-memory store.
    fake = FakeCalendar()
    monkeypatch.setattr(GoogleConnector, "_service", lambda self: fake)
    return fake


@pytest.fixture()
def connected_user(app):
    user = User(google_subject_id="sub-exec", email="exec@example.com", display_name="Exec").save()
    ConnectedAccount(
        user_id=str(user.id), provider="google", provider_account_id="sub-exec",
        granted_scopes=[CAL_EVENTS, CAL_FULL], connection_status="active",
        encrypted_refresh_token=crypto.encrypt("refresh"),
    ).save()
    return user


def _person(user, name, email):
    Person(user_id=str(user.id), status="active", display_name=name,
           names=[name.split()[0]], emails=[email]).save()


def _new_conversation(user):
    from app.models.conversation import Conversation
    return str(Conversation(user_id=str(user.id)).save().id)


def _approve(user, collect_result: dict) -> dict:
    """Simulate client /approve after a HITL confirm preview from collect."""
    assert collect_result.get("requires_confirmation") is True, collect_result
    assert collect_result.get("payload"), collect_result
    assert collect_result.get("executed") is not True
    schema = intent_schemas.for_intent(collect_result["intent"])
    assert schema is not None
    collected = collect_result.get("collected") or {}
    ctx = ((collect_result.get("state") or {}).get("calendar_context")) or {}
    out = collect_service._execute_write_now(
        user, schema, collect_result["payload"], collected, ctx,
    )
    return {**collect_result, **out}


# --- 1: create with a confirmed attendee → confirm preview → approve --------

def test_confirm_attendee_creates_and_returns_structured_success(app, connected_user, fake_calendar):
    _person(connected_user, "Jagan Pon", "jagan.pon@example.com")
    r1 = collect_service.collect(
        connected_user, app.config,
        "create a meeting with Jagan for a client meeting tomorrow from 11 to 12", state={})
    assert r1["reply"] == "attendee_confirm"

    r2 = collect_service.collect(connected_user, app.config, "is correct please go for it", state=r1["state"])
    assert r2.get("reply") == "confirm", r2
    assert r2.get("requires_confirmation") is True
    executed = _approve(connected_user, r2)
    assert executed.get("executed") is True, executed
    assert executed["reply"] == "executed"
    s = executed["success"]
    assert s["guests"] == ["jagan.pon@example.com"]
    assert s["start"] == "11:00 am" and s["end"] == "12:00 pm"
    assert s["event_id"]
    assert len(fake_calendar.store) == 1
    stored = next(iter(fake_calendar.store.values()))
    assert any(a.get("email") == "jagan.pon@example.com" for a in (stored.get("attendees") or []))


# --- 2: a follow-up calendar read returns the newly created event ----------

def test_created_event_is_visible_on_a_following_read(app, connected_user, fake_calendar):
    r1 = collect_service.collect(
        connected_user, app.config, "create an event called Dentist tomorrow from 9 to 10", state={})
    assert r1.get("reply") == "confirm", r1
    _approve(connected_user, r1)

    r2 = collect_service.collect(connected_user, app.config, "what's on my calendar tomorrow", state={})
    assert any("Dentist" == e.get("summary") for e in fake_calendar.store.values())
    assert r2.get("intent") in ("list_events", "list_events_google")


# --- 3: delete and update act on the SAME live event -----------------------

def test_delete_removes_the_same_live_event(app, connected_user, fake_calendar):
    created = collect_service.collect(
        connected_user, app.config, "create an event called Swimming tomorrow from 4 to 5", state={})
    created = _approve(connected_user, created)
    event_id = created["success"]["event_id"]
    assert event_id in fake_calendar.store

    deleted = collect_service.collect(connected_user, app.config, "delete swimming", state={})
    deleted = _approve(connected_user, deleted)
    assert deleted.get("executed") is True, deleted
    assert deleted["success"]["event_id"] == event_id
    assert event_id not in fake_calendar.store


def test_move_patches_the_same_live_event(app, connected_user, fake_calendar):
    created = collect_service.collect(
        connected_user, app.config, "create an event called Standup tomorrow from 9 to 10", state={})
    created = _approve(connected_user, created)
    event_id = created["success"]["event_id"]

    moved = collect_service.collect(connected_user, app.config, "move standup to 2 pm", state={})
    moved = _approve(connected_user, moved)
    assert moved.get("executed") is True, moved
    assert moved["success"]["event_id"] == event_id
    assert event_id in fake_calendar.store


# --- 4: backend recovers a confirmation the client dropped -----------------

def test_backend_recovers_when_client_loses_state(app, connected_user, fake_calendar):
    """Even if the frontend drops `state` for the attendee_confirm reply, a bare
    "yes" on an empty state recovers the stashed confirmation and returns HITL confirm."""
    _person(connected_user, "Jagan Pon", "jagan.pon@example.com")
    conv_id = _new_conversation(connected_user)
    r1 = collect_service.collect(
        connected_user, app.config,
        "create a meeting with Jagan for a client meeting tomorrow from 11 to 12",
        state={}, conversation_id=conv_id)
    assert r1["reply"] == "attendee_confirm"

    r2 = collect_service.collect(
        connected_user, app.config, "yes", state={}, conversation_id=conv_id)
    assert r2.get("reply") == "confirm", r2
    executed = _approve(connected_user, r2)
    assert executed.get("executed") is True, executed
    assert executed["success"]["guests"] == ["jagan.pon@example.com"]


# --- 5: affirmation vocabulary all confirm (HITL preview) ------------------

@pytest.mark.parametrize("affirm", [
    "yes", "yes please", "go ahead", "do it", "proceed", "okay", "sure",
    "is correct please go for it",
])
def test_affirmation_variants_confirm_and_execute(app, connected_user, fake_calendar, affirm):
    _person(connected_user, "Pooja Shetty", "pooja.shetty@cortexcraft.ai")
    r1 = collect_service.collect(
        connected_user, app.config,
        "create a meeting with Pooja for a client meeting tomorrow from 11 to 12", state={})
    assert r1["reply"] == "attendee_confirm", (affirm, r1)
    r2 = collect_service.collect(connected_user, app.config, affirm, state=r1["state"])
    assert r2.get("reply") == "confirm", (affirm, r2)
    assert r2.get("requires_confirmation") is True
    assert r2["reply"] not in ("offtopic", "capabilities", "acknowledgment")
    executed = _approve(connected_user, r2)
    assert executed.get("executed") is True, (affirm, executed)
