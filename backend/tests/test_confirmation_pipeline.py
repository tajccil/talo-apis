"""Central confirmation-pipeline behaviour (shared across every workflow).

Two guarantees, both fixed in the shared confirmation/state layer rather than
per-tool:

* **Cancel wins over routing.** While a workflow is waiting on a follow-up
  question or a confirmation, an explicit "cancel"/"never mind"/"stop" tears the
  pending workflow down — it is NEVER re-read as a fresh "cancel <an event>"
  delete request (which used to hit the calendar delete tool, and error out when
  the calendar wasn't connected).
* **A decline completes.** A plain "no" to the optional "anyone else?" round is
  NOT a cancellation: it closes the round, merges what was collected, and books
  the meeting — success, not execute_error.

Deliberately self-contained (its calendar mock and date helper are inlined
rather than imported from sibling test modules) so it runs unchanged on every
branch this fix is cherry-picked into.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

from app.automation import confirmation

CAL = "https://www.googleapis.com/auth/calendar.events"


def _collect(client, headers, message, state=None):
    return client.post("/api/automation/collect",
                       json={"message": message, "state": state}, headers=headers).get_json()


def _app_tomorrow(client):
    tz = client.application.config.get("DEFAULT_TIMEZONE") or "UTC"
    today = datetime.now(ZoneInfo(tz)).date()
    from datetime import timedelta
    return (today + timedelta(days=1)).isoformat()


def _mock_calendar(monkeypatch, items=()):
    """Minimal stateful in-memory Google Calendar (list/get/insert/patch/delete +
    an always-free freebusy), inlined so this file needs no sibling test module."""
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


def _meet_to_anyone_else(client, headers):
    """Walk a Meet booking to the optional "anyone else?" round (one invitee in)."""
    r = _collect(client, headers, "i need to book a meet")
    r = _collect(client, headers, "project sync", r["state"])
    r = _collect(client, headers, "tomorrow at 4 pm", r["state"])
    r = _collect(client, headers, "5 pm", r["state"])
    r = _collect(client, headers, "alice@example.com", r["state"])
    assert r["missing_fields"] == ["attendees_more"]
    return r


# --- the shared detector ----------------------------------------------------
def test_is_cancellation_matches_abort_phrases():
    for yes in ("cancel", "cancel it", "cancel that", "Cancel it.", "never mind",
                "nevermind", "nvm", "stop", "stop it", "forget it", "forget that",
                "abort", "drop it", "scrap it", "leave it", "don't bother",
                "dont bother"):
        assert confirmation.is_cancellation(yes) is True, yes


def test_is_cancellation_ignores_declines_and_real_commands():
    # A plain decline answers the "anyone else?" round — it must NOT cancel.
    for no in ("no", "nope", "nah", "none", "no one else", "that's all",
               "just me", "no thanks", "yes", "alice@example.com", ""):
        assert confirmation.is_cancellation(no) is False, no
    # A fresh, fully-formed command is a real request, not an abort.
    for cmd in ("cancel the 3pm meeting", "cancel my dentist appointment",
                "stop the recurring standup"):
        assert confirmation.is_cancellation(cmd) is False, cmd


# --- Fix 1: cancel during a pending workflow --------------------------------
def test_never_mind_during_anyone_else_cancels(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    r = _meet_to_anyone_else(client, headers)
    r = _collect(client, headers, "never mind", r["state"])
    assert r["reply"] == "workflow_cancelled"
    assert r.get("tool") != "calendar_cancel_event"
    assert not r.get("complete")


def test_cancel_it_mid_slot_fill_does_not_hit_the_delete_tool(client, make_user, auth_headers):
    """The reported bug: "cancel it" mid-collection was routed to
    calendar_cancel_event and failed with not_connected instead of aborting."""
    headers = auth_headers(make_user())
    r = _collect(client, headers, "i need to book a meet")
    r = _collect(client, headers, "project sync", r["state"])  # still needs a time
    r = _collect(client, headers, "cancel it", r["state"])
    assert r["reply"] == "workflow_cancelled"
    assert r.get("tool") != "calendar_cancel_event"
    assert "error" not in r


def test_stop_during_first_attendee_question_cancels(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    r = _collect(client, headers, "book a meet called standup tomorrow 9 am to 10 am")
    assert r["missing_fields"] == ["attendees"]
    r = _collect(client, headers, "stop", r["state"])
    assert r["reply"] == "workflow_cancelled"


def test_cancel_keyword_with_no_pending_workflow_still_routes_normally(client, make_user, auth_headers):
    """A bare "cancel it" with nothing in flight must NOT be swallowed as an
    abort — with no active workflow to tear down it is not a workflow_cancelled
    reply."""
    headers = auth_headers(make_user())
    r = _collect(client, headers, "cancel it")  # no state, nothing pending
    assert r.get("reply") != "workflow_cancelled"


def test_fresh_cancel_command_still_reaches_the_delete_tool(client, make_user, auth_headers,
                                                            connect_account, monkeypatch):
    """A genuine "cancel <event>" (not mid-workflow) must still delete."""
    user = make_user()
    connect_account(user, [CAL])
    headers = auth_headers(user)
    _mock_calendar(monkeypatch, [{
        "id": "evt_talo", "summary": "Testing Talo",
        "start": {"dateTime": "2026-07-07T10:00:00"}, "end": {"dateTime": "2026-07-07T11:00:00"},
    }])
    r = _collect(client, headers, "cancel the meeting which is testing talo")
    assert r["tool"] == "calendar_cancel_event"
    assert r.get("requires_confirmation") is True or r.get("executed") is True


# --- Fix 2: a decline completes and executes --------------------------------
def test_anyone_else_no_completes_and_executes_when_connected(client, make_user, auth_headers,
                                                              connect_account, monkeypatch):
    user = make_user()
    connect_account(user, [CAL])
    headers = auth_headers(user)
    _mock_calendar(monkeypatch, [])

    r = _meet_to_anyone_else(client, headers)
    r = _collect(client, headers, "no", r["state"])
    assert r["complete"] is True
    assert r.get("reply") != "execute_error"
    assert r.get("requires_confirmation") is True or r.get("executed") is True


def test_anyone_else_no_completes_even_if_client_drops_asked(client, make_user, auth_headers):
    """Robustness: the decline still closes the round when the client fails to
    echo `asked` back — the round is re-detected from the schema itself."""
    headers = auth_headers(make_user())
    r = _meet_to_anyone_else(client, headers)
    state = dict(r["state"])
    state["asked"] = []  # simulate a client that dropped the asked list
    r = _collect(client, headers, "no", state)
    assert r["complete"] is True
    assert r["payload"]["attendees"] == ["alice@example.com"]
