"""Conversational-behaviour conformance tests (deterministic; LLM assist off).

Pins the "behave like ChatGPT" requirements against the rule-only path, which is
also how the assistant behaves whenever the optional Gemini extractor is slow or
unavailable — so these guarantee the behaviour without depending on a live LLM:

* natural bare-hour ranges ("gym from 8 to 9", "dinner 6 to 7") complete an event
* everyday activities ("create dinner tomorrow") classify as a calendar create
  and ask only for the missing required field (the time), never optional ones
* Gmail read phrasings ("show today's emails", "emails from Taj") route to a
  search, never generic help
* every conversational affirmation ("go ahead", "do it", "please do", ...)
  confirms a pending attendee, never dead-ends
* a resolved single event completes a delete; no match returns a plain "not
  found" without inventing an event
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from app.automation import collect_service
from app.models.person import Person
from tests.test_collect_flow import _app_today, _collect
from tests.test_event_resolution import _mock_calendar_list

CAL = "https://www.googleapis.com/auth/calendar.events"


# --- 1 & 11: natural-language time ranges + clean titles --------------------

def test_gym_from_8_to_9_completes_immediately(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    tomorrow = (_app_today(client) + timedelta(days=1)).isoformat()
    r = _collect(client, headers, "Create a gym event tomorrow from 8 to 9")
    assert r["intent"] == "create_calendar_event"
    assert r["collected"]["title"] == "Gym"  # "event" wrapper stripped
    assert r["complete"] is True
    assert r["payload"]["start"] == f"{tomorrow}T08:00:00"
    assert r["payload"]["end"] == f"{tomorrow}T09:00:00"


def test_dinner_6_to_7_uses_evening_heuristic(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    tomorrow = (_app_today(client) + timedelta(days=1)).isoformat()
    r = _collect(client, headers, "Create dinner tomorrow 6 to 7")
    assert r["intent"] == "create_calendar_event"
    assert r["collected"]["title"] == "Dinner"
    assert r["complete"] is True
    # bare "6 to 7" for dinner reads as the evening
    assert r["payload"]["start"] == f"{tomorrow}T18:00:00"
    assert r["payload"]["end"] == f"{tomorrow}T19:00:00"


# --- 2 & 3: required-only completion ---------------------------------------

def test_create_dinner_asks_only_the_time_then_completes(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    r1 = _collect(client, headers, "Create dinner tomorrow")
    assert r1["intent"] == "create_calendar_event"
    assert r1["complete"] is False
    # Only the time is missing — never title/guests/location (those are optional).
    assert set(r1["missing_fields"]) <= {"startTime", "end", "start"}
    assert "title" not in r1["missing_fields"]

    r2 = _collect(client, headers, "6 to 7", r1["state"])
    assert r2["complete"] is True
    # Point 12: a completed create carries a structured payload the client renders.
    assert r2["payload"]["title"] == "Dinner"
    assert r2["payload"]["start"].endswith("T18:00:00")
    assert r2["payload"]["end"].endswith("T19:00:00")


# --- 9: Gmail read intents, never generic help -----------------------------

@pytest.mark.parametrize("message", [
    "Show today's emails",
    "Latest emails",
    "show my emails",
    "list emails",
])
def test_mail_read_phrasings_route_to_search(client, make_user, auth_headers, message):
    headers = auth_headers(make_user())
    r = _collect(client, headers, message)
    assert r.get("reply") not in ("offtopic", "capabilities"), (message, r)
    assert r.get("intent") in ("search_emails", "list_unread"), (message, r)


def test_emails_from_person_route_to_search(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    r = _collect(client, headers, "Emails from Taj")
    assert r.get("reply") not in ("offtopic", "capabilities"), r
    assert r.get("intent") == "search_emails", r


# --- 5 & 14: conversational affirmations confirm a pending action ----------

@pytest.mark.parametrize("affirm", [
    "yes", "yeah", "go ahead", "do it", "please do", "sounds good", "confirm", "okay",
])
def test_affirmation_confirms_pending_attendee(app, make_user, affirm):
    user = make_user()
    Person(user_id=str(user.id), status="active", display_name="Jagan Pon",
           names=["Jagan"], emails=["jagan.pon@example.com"]).save()
    r1 = collect_service.collect(
        user, app.config, "book a meeting with Jagan tomorrow 9 to 10", state={})
    assert r1["reply"] == "attendee_confirm", (affirm, r1)
    r2 = collect_service.collect(user, app.config, affirm, state=r1["state"])
    assert r2.get("reply") != "attendee_confirm", (affirm, r2)
    assert r2.get("collected", {}).get("attendees") == ["jagan.pon@example.com"], (affirm, r2)


# --- 7 & 8: live delete resolution -----------------------------------------

def test_delete_single_live_match_completes(client, make_user, auth_headers, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, [CAL])
    headers = auth_headers(user)
    _mock_calendar_list(monkeypatch, [
        {"id": "e1", "summary": "Swimming",
         "start": {"dateTime": "2026-07-25T16:00:00"}, "end": {"dateTime": "2026-07-25T17:00:00"}},
    ])
    r = _collect(client, headers, "delete swimming")
    assert r["intent"] == "cancel_calendar_event"
    assert r["complete"] is True
    # Connected write returns HITL confirm preview (not auto-executed).
    assert r.get("requires_confirmation") is True
    assert r.get("executed") is not True
    assert r["payload"]["event_id"] == "e1"


def test_delete_no_match_does_not_invent_an_event(client, make_user, auth_headers, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, [CAL])
    headers = auth_headers(user)
    _mock_calendar_list(monkeypatch, [])
    r = _collect(client, headers, "delete swimming")
    assert r["complete"] is False
    assert "swimming" in (r.get("message") or "").lower()
