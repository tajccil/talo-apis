"""Attendee name -> email resolution for calendar writes, and the guarantee
that no bare name ever reaches Google/Outlook as an invalid attendee.

Covers the six requested scenarios:
  1. single contact match            -> confirm (existing UX), then use
  2. multiple matches                -> show ONLY the matching candidates
  3. match from mail history not book -> resolves via the cascade
  4. no match anywhere               -> ask for the email address
  5. user provides the email         -> the pending write resumes and executes
  6. invalid attendee                -> never reaches the connector (raises)

Resolution is provider-agnostic (the shared sender-resolution + attendee layer),
so it behaves the same for Google and Outlook create/update. LLM assist is off,
so these exercise the deterministic paths.
"""
from __future__ import annotations

from datetime import datetime

import pytest

from app.automation import attendee_resolution as ar
from app.automation import collect_service, event_resolution
from app.integrations.core import scope_registry
from app.integrations.google.calendar_connector import CalendarConnector
from app.integrations.microsoft import outlook_calendar_connector as ol
from app.integrations.core.permission_policy import IntegrationError
from app.models.person import Person
from app.services import sender_resolution_service as srs

NOW = datetime(2026, 7, 19, 9, 0)


# ======================================================================
# The shared resolution cascade: Person DB -> Contacts -> mail history
# ======================================================================

def _enable(monkeypatch, *services):
    monkeypatch.setattr(srs.pp, "has_service", lambda user, svc: svc in services)


def _google_contacts(monkeypatch, rows):
    from app.integrations.google.contacts_connector import ContactsConnector
    monkeypatch.setattr(
        ContactsConnector, "execute_read_action",
        lambda self, action, params=None: {"contacts": rows, "count": len(rows)},
    )


def _outlook_contacts(monkeypatch, rows):
    from app.integrations.microsoft.outlook_contacts_connector import OutlookContactsConnector
    monkeypatch.setattr(
        OutlookContactsConnector, "execute_read_action",
        lambda self, action, params=None: {"contacts": rows, "count": len(rows)},
    )


def test_scenario1_single_google_contact_resolves(monkeypatch):
    """One matching contact -> exactly one candidate (the caller confirms it)."""
    monkeypatch.setattr(srs, "find_matching_senders", lambda user, hint: [])
    _enable(monkeypatch, "contacts")
    _google_contacts(monkeypatch, [{"display_name": "Harish Kumar", "email": "harish.kumar@example.com"}])

    out = srs.resolve_person_candidates(object(), "Harish", include_contacts=True)
    assert [(c["name"], c["emails"]) for c in out] == [
        ("Harish Kumar", ["harish.kumar@example.com"]),
    ]


def test_scenario2_multiple_matches_returns_all_matching_only(monkeypatch):
    """Several matches come back as-is -- and an UNRELATED contact the connector
    over-returned is filtered out ("don't invent / show unrelated")."""
    monkeypatch.setattr(srs, "find_matching_senders", lambda user, hint: [])
    _enable(monkeypatch, "contacts")
    _google_contacts(monkeypatch, [
        {"display_name": "Harish Kumar", "email": "harish.kumar@example.com"},
        {"display_name": "Harish Patel", "email": "harish.patel@company.com"},
        {"display_name": "Sunita Rao", "email": "sunita@other.com"},  # not a match
    ])

    out = srs.resolve_person_candidates(object(), "Harish", include_contacts=True)
    names = {c["name"] for c in out}
    assert names == {"Harish Kumar", "Harish Patel"}
    assert "Sunita Rao" not in names


def test_scenario2_partial_and_case_insensitive_match(monkeypatch):
    """"hari" (lowercase, partial) still matches "Harish Kumar"."""
    monkeypatch.setattr(srs, "find_matching_senders", lambda user, hint: [])
    _enable(monkeypatch, "contacts")
    _google_contacts(monkeypatch, [{"display_name": "Harish Kumar", "email": "harish.kumar@example.com"}])

    out = srs.resolve_person_candidates(object(), "hari", include_contacts=True)
    assert [(c["name"], c["emails"]) for c in out] == [
        ("Harish Kumar", ["harish.kumar@example.com"]),
    ]


def test_outlook_contacts_are_searched_too(monkeypatch):
    """Google empty -> Outlook contacts are consulted (both providers)."""
    monkeypatch.setattr(srs, "find_matching_senders", lambda user, hint: [])
    _enable(monkeypatch, "outlook_contacts")
    _outlook_contacts(monkeypatch, [{"name": "Harish Reddy", "emails": ["harish.reddy@gmail.com"]}])

    out = srs.resolve_person_candidates(object(), "Harish", include_contacts=True)
    assert [(c["name"], c["emails"]) for c in out] == [
        ("Harish Reddy", ["harish.reddy@gmail.com"]),
    ]


def test_scenario3_mail_history_when_contacts_empty(monkeypatch):
    """No contact match anywhere -> the mail-history stage still resolves."""
    monkeypatch.setattr(srs, "find_matching_senders", lambda user, hint: [])
    _enable(monkeypatch, "gmail")  # contacts services disabled -> contacts stage empty
    monkeypatch.setattr(
        srs, "_live_search_gmail",
        lambda user, hint: [{"name": "Harish From Mail", "emails": ["harish@mail.com"]}],
    )

    out = srs.resolve_person_candidates(object(), "Harish", include_contacts=True)
    assert [(c["name"], c["emails"]) for c in out] == [
        ("Harish From Mail", ["harish@mail.com"]),
    ]


def test_scenario4_no_match_anywhere_returns_empty(monkeypatch):
    monkeypatch.setattr(srs, "find_matching_senders", lambda user, hint: [])
    _enable(monkeypatch)  # nothing connected
    out = srs.resolve_person_candidates(object(), "Zzyzx", include_contacts=True)
    assert out == []


def test_email_search_does_not_search_contacts(monkeypatch):
    """Regression guard: mail search (include_contacts default False) must NOT
    consult contacts -- its cascade stays Person DB -> mail history."""
    monkeypatch.setattr(srs, "find_matching_senders", lambda user, hint: [])
    called = {"contacts": False}

    def boom(user, hint):
        called["contacts"] = True
        return []

    monkeypatch.setattr(srs, "_search_contacts", boom)
    monkeypatch.setattr(srs, "_live_search_gmail", lambda user, hint: [])
    monkeypatch.setattr(srs, "_live_search_outlook_mail", lambda user, hint: [])

    srs.resolve_person_candidates(object(), "Harish")  # no include_contacts
    assert called["contacts"] is False


# ======================================================================
# attendee_resolution: prompts + the "ask for email" resume
# ======================================================================

def test_multi_candidate_prompt_lists_name_and_email():
    prompt = ar.build_prompt("Harish", [
        {"name": "Harish Kumar", "email": "harish.kumar@example.com"},
        {"name": "Harish Patel", "email": "harish.patel@company.com"},
    ])
    assert "1. Harish Kumar — harish.kumar@example.com" in prompt
    assert "2. Harish Patel — harish.patel@company.com" in prompt


def test_email_prompt_names_the_missing_person():
    msg = ar.build_email_prompt("Harish")
    assert "Harish" in msg and "email" in msg.lower()


def test_interpret_email_reply_typed_address():
    assert ar.interpret_email_reply("harish@x.com") == {"action": "typed_email", "email": "harish@x.com"}


def test_interpret_email_reply_another_name():
    assert ar.interpret_email_reply("Rizwan") == {"action": "retry_name", "hint": "Rizwan"}


def test_interpret_email_reply_strips_conversational_leadin():
    # "I said Jagan" must resolve the NAME "Jagan", not the whole sentence.
    assert ar.interpret_email_reply("I said Jagan") == {"action": "retry_name", "hint": "Jagan"}
    assert ar.interpret_email_reply("it's Rizwan") == {"action": "retry_name", "hint": "Rizwan"}
    assert ar.interpret_email_reply("try Rizwan") == {"action": "retry_name", "hint": "Rizwan"}


def test_interpret_email_reply_cancel():
    assert ar.interpret_email_reply("never mind")["action"] == "cancel"
    assert ar.interpret_email_reply("no attendees")["action"] == "cancel"


# ======================================================================
# The write gate (collect_service): strips non-emails, asks, never leaks
# ======================================================================

class _Schema:
    intent = "create_meeting"
    tool = "calendar_create_event"


def test_gate_passes_valid_email_untouched(monkeypatch):
    collected = {"attendees": ["real@x.com"]}
    ctx = {}
    out = collect_service._gate_write_attendees(object(), _Schema(), collected, ctx, [], None)
    assert out is None
    assert collected["attendees"] == ["real@x.com"]


def test_gate_strips_bare_name_and_asks_for_email(monkeypatch):
    monkeypatch.setattr(ar, "resolve_hint", lambda user, hint: {"status": ar.NEEDS_EMAIL})
    collected = {"attendees": ["harish"]}
    ctx = {}
    out = collect_service._gate_write_attendees(object(), _Schema(), collected, ctx, [], None)
    assert out["reply"] == "attendee_email"
    # the bare name never survives on the payload
    assert collected["attendees"] == []
    assert ctx["pending_attendee_email"]["hint"] == "harish"


def test_gate_bare_name_with_candidates_asks_to_confirm(monkeypatch):
    monkeypatch.setattr(ar, "resolve_hint", lambda user, hint: {
        "status": ar.NEEDS_CONFIRM,
        "candidates": [{"name": "Harish Kumar", "email": "harish.kumar@example.com"}],
    })
    collected = {"attendees": ["harish"]}
    ctx = {}
    out = collect_service._gate_write_attendees(object(), _Schema(), collected, ctx, [], None)
    assert out["reply"] == "attendee_confirm"
    assert "harish.kumar@example.com" in out["message"]
    assert "Harish Kumar" in out["message"]
    assert collected["attendees"] == []


def test_gate_keeps_valid_drops_invalid_when_mixed(monkeypatch):
    monkeypatch.setattr(ar, "resolve_hint", lambda user, hint: {"status": ar.NEEDS_EMAIL})
    collected = {"attendees": ["real@x.com", "harish"]}
    ctx = {}
    collect_service._gate_write_attendees(object(), _Schema(), collected, ctx, [], None)
    assert collected["attendees"] == ["real@x.com"]  # valid kept, name pulled out


# ======================================================================
# Scenario 6: the connector backstop -- a bare name can NEVER 400 Google/Outlook
# ======================================================================

def _google():
    return CalendarConnector.__new__(CalendarConnector)  # no OAuth init needed for body-build


def test_google_create_rejects_non_email():
    with pytest.raises(IntegrationError):
        _google()._build_event_body({"title": "X", "attendees": ["harish"]})


def test_google_create_accepts_email():
    body = _google()._build_event_body({"title": "X", "attendees": ["harish@x.com"]})
    assert body["attendees"] == [{"email": "harish@x.com"}]


def test_google_update_merge_rejects_non_email(monkeypatch):
    conn = _google()
    monkeypatch.setattr(
        CalendarConnector, "_service",
        lambda self: type("S", (), {"events": lambda s: type("E", (), {
            "get": lambda s2, calendarId=None, eventId=None: type("R", (), {
                "execute": lambda s3: {"id": eventId, "attendees": []}})()})()})(),
    )
    with pytest.raises(IntegrationError):
        conn._prepare_update({"event_id": "e1", "attendees_mode": "add", "attendees": ["harish"]})


def test_outlook_create_rejects_non_email():
    with pytest.raises(IntegrationError):
        ol._build_event_body({"title": "X", "attendees": ["harish"]})


def test_outlook_create_accepts_email():
    body = ol._build_event_body({"title": "X", "attendees": ["harish@x.com"]})
    assert body["attendees"] == [{"emailAddress": {"address": "harish@x.com"}, "type": "required"}]


def test_outlook_update_merge_rejects_non_email():
    conn = ol.OutlookCalendarConnector.__new__(ol.OutlookCalendarConnector)
    with pytest.raises(IntegrationError):
        conn._merge_added_attendees({"event_id": "e1", "attendees_mode": "add", "attendees": ["harish"]})


# ======================================================================
# Scenarios 4 + 5 end-to-end (update path executes): name with no match ->
# assistant asks for the email -> user provides it -> the write resumes.
# ======================================================================

def _person(user, **kw):
    d = {"user_id": str(user.id), "status": "active"}
    d.update(kw)
    return Person(**d).save()


def _seed_event():
    ctx: dict = {}
    event_resolution.remember_event(ctx, "last_created_event", {
        "id": "evt123", "summary": "Meeting", "start": "2026-07-20T20:00:00",
        "end": "2026-07-20T21:00:00", "calendar_id": "primary", "provider": "google",
    })
    store = {"evt123": {"id": "evt123", "summary": "Meeting",
                        "attendees": [{"email": "jagan@x.com", "responseStatus": "accepted"}]}}
    return ctx, store


class _Exec:
    def __init__(self, data): self._data = data
    def execute(self): return self._data


def _wire(monkeypatch, store, patched):
    class _Events:
        def get(self, calendarId=None, eventId=None):
            return _Exec(store[eventId])

        def patch(self, calendarId=None, eventId=None, body=None, sendUpdates=None):
            patched.append({"event_id": eventId, "body": body})
            return _Exec({"id": eventId, "summary": "Meeting", "htmlLink": "http://x",
                          "attendees": body.get("attendees")})

        def insert(self, **kw):
            raise AssertionError("must not create a new event")

        def list(self, **kw):
            return _Exec({"items": list(store.values())})

    class Svc:
        def events(self): return _Events()

    monkeypatch.setattr(CalendarConnector, "_service", lambda self: Svc())


def test_end_to_end_no_match_asks_email_then_resumes(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    # Calendar stays connected (so the event pins + the write runs); the people
    # lookup sources are all off, so "Harish" resolves to nothing anywhere.
    # NB: collect_service shares this same permission_policy module, so the mock
    # must keep calendar True -- only the lookup services are disabled.
    monkeypatch.setattr(srs.pp, "has_service", lambda u, svc: svc == "calendar")
    ctx, store = _seed_event()
    patched: list = []
    _wire(monkeypatch, store, patched)

    state = {"intent": None, "collected": {}, "asked": [], "calendar_context": ctx}
    r1 = collect_service.collect(user, app.config, "Add Harish to that meeting", state=state, now=NOW)
    # Scenario 4: it asks for the address rather than erroring or dropping.
    assert r1["reply"] == "attendee_email", r1
    assert "Harish" in r1["message"]
    assert not patched  # nothing written yet

    # Escape hatch: an unrelated request during the email ask must NOT be looked
    # up as a contact name -- it should abandon the ask and answer the new query.
    r_escape = collect_service.collect(
        user, app.config, "what do I have in my calendar", state=r1["state"], now=NOW,
    )
    assert r_escape.get("reply") != "attendee_email", r_escape
    assert "email address" not in (r_escape.get("message") or "")

    # Scenario 5: the user provides the email -> the update resumes and executes.
    r2 = collect_service.collect(user, app.config, "harish@example.com", state=r1["state"], now=NOW)
    assert r2.get("executed") is True, r2
    assert len(patched) == 1 and patched[0]["event_id"] == "evt123"
    emails = [a["email"] for a in patched[0]["body"]["attendees"]]
    # Scenario 6: only real addresses reached Google -- existing guest + the new one.
    assert "harish@example.com" in emails and "jagan@x.com" in emails
    assert all("@" in e for e in emails)


# ======================================================================
# Scenarios 4 + 5 end-to-end for OUTLOOK (provider parity): only Microsoft
# connected -> routes to Outlook; the same ask -> resume -> Graph PATCH path.
# ======================================================================

def test_end_to_end_outlook_no_match_asks_email_then_resumes(app, make_user, monkeypatch):
    from types import SimpleNamespace
    from app.integrations.core import crypto, scope_registry as sr
    from app.integrations.microsoft import graph_client
    from app.models import ConnectedAccount

    user = make_user()
    ConnectedAccount(
        user_id=str(user.id), provider="microsoft", provider_account_id="ms-oid-1",
        granted_scopes=list(sr.scopes_for("outlook_calendar")), connection_status="active",
        encrypted_refresh_token=crypto.encrypt("rt"),
    ).save()

    graph_client._breaker.reset()
    monkeypatch.setattr(graph_client.token_manager, "get_access_token", lambda account: "tok")
    calls = []

    def fake_request(method, url, headers=None, params=None, json=None, data=None, timeout=None):
        calls.append(SimpleNamespace(method=method, url=url, json=json))
        if method == "GET":  # event read (resolution + pre-merge roster)
            payload = {"id": "ol-evt1", "subject": "Meeting", "attendees": [
                {"emailAddress": {"address": "old@x.com"}, "type": "required",
                 "status": {"response": "accepted"}}]}
        else:  # PATCH echoes the merged roster
            payload = {"id": "ol-evt1", "subject": "Meeting",
                       "attendees": (json or {}).get("attendees", [])}

        class _R:
            status_code = 200
            content = b"{}"
            def json(self_): return payload
            def raise_for_status(self_): pass
        return _R()

    monkeypatch.setattr(graph_client.requests, "request", fake_request)

    ctx: dict = {}
    event_resolution.remember_event(ctx, "last_created_event", {
        "id": "ol-evt1", "summary": "Meeting", "start": "2026-07-20T20:00:00",
        "end": "2026-07-20T21:00:00", "calendar_id": "primary", "provider": "microsoft",
    })

    state = {"intent": None, "collected": {}, "asked": [], "calendar_context": ctx}
    r1 = collect_service.collect(user, app.config, "Add Harish to that meeting", state=state, now=NOW)
    assert r1["reply"] == "attendee_email", r1  # Scenario 4: asks for the address
    assert "Harish" in r1["message"]

    r2 = collect_service.collect(user, app.config, "harish@example.com", state=r1["state"], now=NOW)
    assert r2.get("executed") is True, r2  # Scenario 5: resumes + executes on Outlook
    patch = next(c for c in calls if c.method == "PATCH")
    addrs = {a["emailAddress"]["address"] for a in patch.json["attendees"]}
    # Scenario 6: only real addresses reached Graph -- existing guest + the new one.
    assert addrs == {"old@x.com", "harish@example.com"}


def test_create_meet_invitee_no_match_asks_email_then_resumes(app, make_user, connect_account, monkeypatch):
    """Create/meet path: an unresolvable invitee name -> ask for the email ->
    the SAME booking resumes with that address (not stuck, name never kept)."""
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    # No Person + no lookup services connected -> "Harish" resolves to nothing.
    monkeypatch.setattr(srs.pp, "has_service", lambda u, svc: svc in ("calendar", "meet"))

    state = {}
    for msg in ["i need to book a meet", "project sync", "tomorrow at 4 pm", "5 pm"]:
        r = collect_service.collect(user, app.config, msg, state=state, now=NOW)
        state = r["state"]
    # Now at the "who should I invite?" question -> a bare name that won't resolve.
    r = collect_service.collect(user, app.config, "Harish", state=state, now=NOW)
    assert r["reply"] == "attendee_email", r  # Scenario 4 on the create path
    assert "Harish" in r["message"]

    # Scenario 5: provide the address -> booking resumes, name replaced by email.
    r = collect_service.collect(user, app.config, "harish@example.com", state=r["state"], now=NOW)
    collected = r.get("collected") or (r.get("state") or {}).get("collected") or {}
    assert collected.get("attendees") == ["harish@example.com"]
    assert r.get("reply") != "attendee_email"  # no longer stuck asking


# ======================================================================
# Correction DURING the confirm turn: candidates are shown, then the user
# names a DIFFERENT person ("I said Jagan"). The reasoning layer extracts the
# entity and a FRESH search runs for it -- the confirm prompt must never be
# re-asked about the first candidate, and the corrected name (not the framing)
# is what gets searched.
# ======================================================================

def test_confirm_turn_correction_searches_corrected_name(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    monkeypatch.setattr(srs.pp, "has_service", lambda u, svc: svc in ("calendar", "meet"))

    searched: list = []

    def fake_resolve(user, hint):
        searched.append(hint)
        if hint.strip().lower() == "jagan":
            return {"status": ar.NEEDS_CONFIRM,
                    "candidates": [{"name": "Jagan Rao", "email": "jagan.rao@x.com"}]}
        return {"status": ar.NEEDS_CONFIRM,
                "candidates": [{"name": "Taj Shaik", "email": "taj.shaik@x.com"}]}

    monkeypatch.setattr(ar, "resolve_hint", fake_resolve)

    state = {}
    for msg in ["i need to book a meet", "project sync", "tomorrow at 4 pm", "5 pm"]:
        r = collect_service.collect(user, app.config, msg, state=state, now=NOW)
        state = r["state"]

    # "who should I invite?" -> "Taj" -> confirm prompt about Taj.
    r = collect_service.collect(user, app.config, "Taj", state=state, now=NOW)
    assert r["reply"] == "attendee_confirm", r
    assert "Taj Shaik" in r["message"]

    # Correction: "I said Jagan" -> a FRESH search for "Jagan" (the entity, not
    # the whole sentence), and a confirm about Jagan -- never Taj again.
    r = collect_service.collect(user, app.config, "I said Jagan", state=r["state"], now=NOW)
    assert r["reply"] == "attendee_confirm", r
    assert "Jagan Rao" in r["message"]
    assert "Taj" not in r["message"]
    # The corrected NAME was searched, not the framing "I said Jagan".
    assert "Jagan" in searched
    assert "I said Jagan" not in searched
