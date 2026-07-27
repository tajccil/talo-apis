"""The generic Event Resolution Engine (app.automation.event_resolution).

Every mutating calendar action resolves its target event through this one
engine, so these tests pin the three outcomes (resolved / selection / none), the
conversation-memory that powers "move it"/"delete it", the structured
``event_selection`` cards, and resume-by-``event_id`` after a card tap — plus the
end-to-end wiring through ``/api/automation/collect``.
"""
from datetime import datetime

from app.automation import calendar_flow
from app.automation import event_resolution as er
from app.integrations.google import registry as google_registry

NOW = datetime(2026, 7, 6, 9, 0)
CAL = "https://www.googleapis.com/auth/calendar.events"


def _collect(client, headers, message, state=None):
    return client.post(
        "/api/automation/collect",
        json={"message": message, "state": state},
        headers=headers,
    ).get_json()


def _no_search(*_a, **_k):
    raise AssertionError("resolution must not search when context resolves it")


# --- STEP 1: conversation context ------------------------------------------

def test_contextual_reference_resolves_from_memory_without_searching():
    ctx = {}
    er.remember_event(ctx, "last_created_event",
                      {"id": "e1", "summary": "Standup", "start": {"dateTime": "2026-07-07T10:00:00"}})
    out = er.resolve_event(
        None, action="update", collected={"title": "it"}, now=NOW,
        calendar_context=ctx, message="move it to 6 pm", search_events=_no_search,
    )
    assert out["status"] == er.RESOLVED
    assert out["event"]["event_id"] == "e1"


def test_empty_title_with_single_memory_resolves():
    ctx = {}
    er.remember_event(ctx, "last_created_event", {"id": "e9", "summary": "Sync"})
    out = er.resolve_event(
        None, action="cancel", collected={}, now=NOW,
        calendar_context=ctx, message="delete it", search_events=_no_search,
    )
    assert out["status"] == er.RESOLVED and out["event"]["event_id"] == "e9"


def test_memory_slot_priority_selected_beats_created():
    ctx = {}
    er.remember_event(ctx, "last_created_event", {"id": "created", "summary": "A"})
    er.remember_event(ctx, "last_selected_event", {"id": "selected", "summary": "B"})
    assert er.single_referenced_event(ctx)["id"] == "selected"


def test_two_referenced_events_is_not_a_single_reference():
    # last_search_results with >1 entries is ambiguous -> not auto-resolvable.
    ctx = {}
    er.remember_search_results(ctx, [{"id": "a", "summary": "X"}, {"id": "b", "summary": "Y"}])
    assert er.single_referenced_event(ctx) is None


# --- Claire / Q3: active-event recency (reminder follow-up targeting) --------

_CLAIRE = {
    "id": "evt-claire",
    "summary": "Catch Up With Claire",
    "calendar_id": "primary",
    "start": {"dateTime": "2026-07-20T15:00:00"},
}
_Q3 = {
    "id": "evt-q3",
    "summary": "Finish Q3 Presentation",
    "calendar_id": "primary",
    "start": {"dateTime": "2026-07-28T10:00:00"},
}


def test_recent_event_followup_binds_to_newest_create():
    """1. Recent event follow-up — 'remind me the day before' → Q3, not Claire."""
    ctx = {}
    er.remember_event(ctx, "last_created_event", _CLAIRE)
    er.remember_event(ctx, "last_selected_event", _CLAIRE)  # older interaction
    er.remember_event(ctx, "last_created_event", _Q3)       # most recent create
    assert er.single_referenced_event(ctx)["id"] == "evt-q3"
    assert ctx.get("last_selected_event") is None  # stale Claire slot cleared
    out = er.resolve_event(
        None, action="update", collected={}, now=NOW,
        calendar_context=ctx, message="remind me the day before",
        search_events=_no_search,
    )
    assert out["status"] == er.RESOLVED
    assert out["event"]["event_id"] == "evt-q3"


def test_older_event_still_in_history_does_not_steal_followup():
    """2. Older event still in history — Claire remains visible but inactive."""
    ctx = {
        # Pre-active_event stale state: Claire in a higher-priority slot than Q3.
        "last_updated_event": dict(_CLAIRE),
        "last_created_event": dict(_Q3),
        "last_search_results": [dict(_CLAIRE), dict(_Q3)],
    }
    # Without active_event, disagreeing slots must NOT guess Claire.
    assert er.single_referenced_event(ctx) is None
    # After the newest create is remembered properly, Q3 becomes active.
    er.remember_event(ctx, "last_created_event", _Q3)
    assert er.single_referenced_event(ctx)["id"] == "evt-q3"
    # Claire can still sit in non-resolution history (deleted / search list).
    ctx["last_deleted_event"] = dict(_CLAIRE)
    assert er.single_referenced_event(ctx)["id"] == "evt-q3"


def test_explicit_event_name_overrides_active_event():
    """3. Explicit override — naming Claire must not short-circuit to active Q3."""
    ctx = {}
    er.remember_event(ctx, "last_created_event", _Q3)
    assert er.single_referenced_event(ctx)["id"] == "evt-q3"

    searched = []

    def _search(_u, collected, _n):
        searched.append(collected.get("title"))
        return [dict(_CLAIRE)]

    out = er.resolve_event(
        None, action="update",
        collected={"title": "Catch Up With Claire"},
        now=NOW, calendar_context=ctx,
        message="remind me the day before Catch Up With Claire",
        search_events=_search,
    )
    assert searched == ["Catch Up With Claire"]
    assert out["status"] == er.RESOLVED
    assert out["event"]["event_id"] == "evt-claire"


def test_ambiguous_reference_does_not_guess_event():
    """4. Ambiguous reference — multiple candidates → no auto-pick.

    Do not use title ``"it"``: substring match falsely hits Claire's ``With``.
    Use a generic noun (``meeting``) or an empty contextual title instead.
    """
    ctx = {}
    er.remember_search_results(ctx, [dict(_CLAIRE), dict(_Q3)])
    assert er.single_referenced_event(ctx) is None
    # Disagreeing legacy slots (no active_event) must also refuse to guess.
    stale = {
        "last_updated_event": dict(_CLAIRE),
        "last_created_event": dict(_Q3),
    }
    assert er.single_referenced_event(stale) is None

    out = er.resolve_event(
        None, action="update", collected={"title": "meeting"}, now=NOW,
        calendar_context=ctx, message="remind me about the meeting",
        search_events=lambda *_a, **_k: [dict(_CLAIRE), dict(_Q3)],
    )
    assert out["status"] == er.SELECTION
    ids = {e["event_id"] for e in out["selection"]["events"]}
    assert ids == {"evt-claire", "evt-q3"}

    # Empty contextual title + multi search hits → clarify, never auto-pick.
    out2 = er.resolve_event(
        None, action="update", collected={}, now=NOW,
        calendar_context=ctx, message="remind me the day before",
        search_events=lambda *_a, **_k: [dict(_CLAIRE), dict(_Q3)],
    )
    assert out2["status"] == er.SELECTION
    ids2 = {e["event_id"] for e in out2["selection"]["events"]}
    assert ids2 == {"evt-claire", "evt-q3"}


# --- STEP 2: search -> the three outcomes ----------------------------------

def test_single_match_resolves_and_is_remembered():
    ctx = {}
    out = er.resolve_event(
        None, action="update", collected={"title": "Standup"}, now=NOW,
        calendar_context=ctx,
        search_events=lambda u, c, n: [{"id": "s1", "summary": "Standup",
                                        "start": {"dateTime": "2026-07-07T10:00:00"}}],
    )
    assert out["status"] == er.RESOLVED and out["event"]["event_id"] == "s1"
    assert ctx["last_selected_event"]["id"] == "s1"  # remembered for the next turn


def test_multiple_matches_return_structured_selection_cards():
    events = [
        {"id": "a", "summary": "Client Review",
         "start": {"dateTime": "2026-07-07T14:00:00"}, "end": {"dateTime": "2026-07-07T15:00:00"},
         "organizer": {"displayName": "Me"}, "location": "Room 1",
         "attendees": [{"email": "john@x.com", "displayName": "John"}]},
        {"id": "b", "summary": "Client Review",
         "start": {"dateTime": "2026-07-10T11:00:00"}, "end": {"dateTime": "2026-07-10T12:00:00"}},
    ]
    out = er.resolve_event(
        None, action="delete", collected={"title": "Client Review"}, now=NOW,
        calendar_context={}, search_events=lambda u, c, n: events,
    )
    assert out["status"] == er.SELECTION
    sel = out["selection"]
    assert sel["type"] == "event_selection"
    assert sel["action"] == "delete"
    assert len(sel["events"]) == 2
    card = sel["events"][0]
    assert card == {
        "event_id": "a", "title": "Client Review", "date": "Tue, Jul 7",
        "time": "2:00 PM - 3:00 PM", "organizer": "Me", "attendees": ["John"],
        "location": "Room 1", "meeting_link": None,
    }


def test_no_match_returns_none_outcome_with_message():
    out = er.resolve_event(
        None, action="cancel", collected={"title": "Ghost"}, now=NOW,
        calendar_context={}, search_events=lambda u, c, n: [],
    )
    assert out["status"] == er.NONE
    assert "couldn't find any event" in out["message"]
    assert "Ghost" in out["message"]


# --- resume by event_id (a tapped card) ------------------------------------

def test_event_id_short_circuits_to_resolved():
    out = er.resolve_event(
        None, action="cancel", collected={"event_id": "z9", "title": "x"}, now=NOW,
        calendar_context={}, search_events=_no_search,
    )
    assert out["status"] == er.RESOLVED and out["event"]["event_id"] == "z9"


# --- memory hygiene: a deleted event stops resolving future mutations ------

def test_forget_event_removes_it_from_resolution_slots():
    ctx = {}
    er.remember_event(ctx, "last_created_event", {"id": "gone", "summary": "Doomed"})
    assert ctx.get("active_event", {}).get("id") == "gone"
    er.remember_event(ctx, "last_deleted_event", {"id": "gone", "summary": "Doomed"})
    er.forget_event(ctx, "gone")
    assert "last_created_event" not in ctx
    assert "active_event" not in ctx
    assert ctx["last_deleted_event"]["id"] == "gone"  # kept for reference
    assert er.single_referenced_event(ctx) is None


# --- enrich_execute_response memory capture (the "create -> move it" seed) --

def test_create_execute_records_last_created_event():
    state = calendar_flow.enrich_execute_response(
        "calendar_create_event",
        {"calendar_id": "primary", "title": "Standup"},
        {"status": "created", "event_id": "evt_new", "title": "Standup",
         "start": "2026-07-07T17:00:00", "end": "2026-07-07T18:00:00"},
        None,
    )
    ctx = state["calendar_context"]
    assert ctx["last_created_event"]["id"] == "evt_new"


def test_cancel_execute_records_and_forgets_for_resolution():
    prior = {"calendar_context": {}}
    calendar_flow.enrich_execute_response(
        "calendar_create_event", {"title": "Standup"},
        {"status": "created", "event_id": "evt_new", "title": "Standup"}, prior,
    )
    # thread the created memory forward, then cancel it
    prior_state = {"calendar_context": {"last_created_event": {"id": "evt_new", "summary": "Standup"}}}
    state = calendar_flow.enrich_execute_response(
        "calendar_cancel_event", {"event_id": "evt_new", "title": "Standup"},
        {"status": "cancelled", "event_id": "evt_new", "title": "Standup"}, prior_state,
    )
    ctx = state["calendar_context"]
    assert ctx["last_deleted_event"]["id"] == "evt_new"
    assert er.single_referenced_event(ctx) is None  # no longer resolvable


# --- end-to-end through /api/automation/collect ----------------------------

def _mock_calendar_list(monkeypatch, items):
    """Stateful in-memory Google Calendar: list serves the seeded ``items`` and
    write calls (insert/patch/delete) mutate the same store, so a resolved
    cancel/update now actually executes (the backend owns execution) instead of
    only being previewed."""
    from app.integrations.core.base_connector import GoogleConnector

    store = {e["id"]: e for e in items}
    seq = {"n": 0}

    class _Exec:
        def __init__(self, payload):
            self._payload = payload

        def execute(self):
            return self._payload

    class Svc:
        def events(self):
            return self

        def calendarList(self):
            class C:
                def list(self_inner):
                    return _Exec({"items": [{"id": "primary", "summary": "Primary", "primary": True}]})
            return C()

        def freebusy(self):
            class F:
                def query(self_inner, body=None):
                    ids = [i["id"] for i in (body or {}).get("items", [])] or ["primary"]
                    return _Exec({"calendars": {i: {"busy": []} for i in ids}})
            return F()

        def list(self, q=None, **kwargs):
            vals = [e for e in store.values() if e.get("status") != "cancelled"]
            if q:
                vals = [e for e in vals if q.lower() in (e.get("summary") or "").lower()]
            return _Exec({"items": vals})

        def get(self, calendarId="primary", eventId=None, **kwargs):
            return _Exec(store.get(eventId, {"id": eventId}))

        def insert(self, calendarId="primary", body=None, conferenceDataVersion=0, sendUpdates=None, **kwargs):
            seq["n"] += 1
            eid = f"new{seq['n']}"
            ev = dict(body or {})
            ev.update({"id": eid, "htmlLink": f"https://cal/{eid}", "status": "confirmed"})
            if conferenceDataVersion:
                ev["hangoutLink"] = f"https://meet.google.com/{eid}"
            store[eid] = ev
            return _Exec(ev)

        def patch(self, calendarId="primary", eventId=None, body=None, sendUpdates=None, **kwargs):
            ev = store.setdefault(eventId, {"id": eventId})
            ev.update(body or {})
            return _Exec(ev)

        def delete(self, calendarId="primary", eventId=None, sendUpdates=None, **kwargs):
            store.pop(eventId, None)
            return _Exec({})

    monkeypatch.setattr(GoogleConnector, "_service", lambda self: Svc())
    return store


def test_collect_multiple_matches_returns_event_selection(client, make_user, auth_headers, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, [CAL])
    headers = auth_headers(user)
    _mock_calendar_list(monkeypatch, [
        {"id": "e1", "summary": "Client Review", "start": {"dateTime": "2026-07-07T14:00:00"},
         "end": {"dateTime": "2026-07-07T15:00:00"}},
        {"id": "e2", "summary": "Client Review", "start": {"dateTime": "2026-07-10T11:00:00"},
         "end": {"dateTime": "2026-07-10T12:00:00"}},
    ])

    r = _collect(client, headers, "delete client review")
    assert r["intent"] == "cancel_calendar_event"
    assert r["complete"] is False
    assert r["reply"] == "event_selection"
    sel = r["event_selection"]
    assert sel["type"] == "event_selection" and sel["action"] == "cancel"
    assert {c["event_id"] for c in sel["events"]} == {"e1", "e2"}
    # The state must carry the intent so a card tap can resume it.
    assert r["state"]["intent"] == "cancel_calendar_event"


def test_collect_resume_by_event_id_after_selection(client, make_user, auth_headers, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, [CAL])
    headers = auth_headers(user)
    _mock_calendar_list(monkeypatch, [
        {"id": "e1", "summary": "Client Review", "start": {"dateTime": "2026-07-07T14:00:00"}},
        {"id": "e2", "summary": "Client Review", "start": {"dateTime": "2026-07-10T11:00:00"}},
    ])

    first = _collect(client, headers, "cancel client review")
    assert first["reply"] == "event_selection"

    # Frontend sends back only the chosen event_id, on the carried state.
    state = first["state"]
    state["collected"]["event_id"] = "e2"
    r = _collect(client, headers, "that one", state=state)
    assert r["complete"] is True
    assert r["mode"] == "write"
    # HITL: connected write returns confirm preview; client /approve executes.
    assert r.get("requires_confirmation") is True
    assert r.get("executed") is not True
    assert (r.get("payload") or {}).get("event_id") == "e2"


def test_collect_no_match_is_friendly_not_stuck(client, make_user, auth_headers, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, [CAL])
    headers = auth_headers(user)
    _mock_calendar_list(monkeypatch, [])

    r = _collect(client, headers, "cancel the quarterly ghost meeting")
    assert r["complete"] is False
    assert "couldn't find any event" in (r.get("message") or "")


def test_collect_move_it_after_create_uses_memory(client, make_user, auth_headers, connect_account, monkeypatch):
    """The headline flow: create an event, then 'move it' with no name resolves
    to that event from conversation memory — never searches, never re-asks."""
    user = make_user()
    connect_account(user, [CAL])
    headers = auth_headers(user)
    # Seed the live calendar with the remembered event so the update connector
    # can merge "6 pm" onto its real start date (empty get → no silent no-op).
    store = _mock_calendar_list(monkeypatch, [{
        "id": "evt_created", "summary": "Standup",
        "start": {"dateTime": "2026-07-07T17:00:00"},
        "end": {"dateTime": "2026-07-07T18:00:00"},
    }])

    seed_state = calendar_flow.enrich_execute_response(
        "calendar_create_event",
        {"calendar_id": "primary", "title": "Standup"},
        {"status": "created", "event_id": "evt_created", "title": "Standup",
         "start": "2026-07-07T17:00:00", "end": "2026-07-07T18:00:00"},
        None,
    )

    r = _collect(client, headers, "move it to 6 pm", state=seed_state)
    assert r["intent"] == "update_calendar_event"
    assert r["complete"] is True
    # Memory resolved the event; HITL holds execution for /approve.
    assert r.get("requires_confirmation") is True
    assert r.get("executed") is not True
    assert (r.get("payload") or {}).get("event_id") == "evt_created"
    assert seed_state["calendar_context"].get("active_event", {}).get("id") == "evt_created" or (
        er.single_referenced_event(seed_state["calendar_context"]) or {}
    ).get("id") == "evt_created"
