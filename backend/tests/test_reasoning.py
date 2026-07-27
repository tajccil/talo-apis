"""The shared reasoning layer: inquiry classification + follow-up interpretation.

These exercise the deterministic path (LLM assist is off in TestConfig), which
is exactly the graceful-degradation contract: the assistant must still reason
about connection questions and corrections without a Gemini key. The LLM path
is a strict upgrade layered on top and is covered by the llm_extractor contract
elsewhere.
"""
from __future__ import annotations

from app.automation import collect_service
from app.automation import reasoning as r
from app.integrations.core import crypto, scope_registry
from app.models import ConnectedAccount


# --- 1. inquiry classification: connection vs capability vs data -----------

def test_connection_question_is_not_a_data_request():
    """'Do I have Teams calendar?' asks about a CONNECTION, not the calendar."""
    assert r.classify_inquiry({}, "Do I have Teams calendar?") == "connection"
    assert r.classify_inquiry({}, "Is my Outlook connected?") == "connection"
    assert r.classify_inquiry({}, "have you got access to my Gmail?") == "connection"


def test_data_and_action_requests_are_never_connection_questions():
    for msg in (
        "What's on my Teams calendar today?",
        "show my unread email",
        "schedule a meeting tomorrow at 4pm",
        "any meetings tomorrow?",
    ):
        assert r.classify_inquiry({}, msg) is None, msg


def test_which_calendars_stays_a_listing_request_not_a_connection_question():
    """'which calendars are connected' is the list-calendars tool (sub-calendars),
    NOT a connection question — the reasoning layer must not steal it."""
    assert r.classify_inquiry({}, "which calendars are connected") is None
    # But an account/integration-scoped one IS a connection question.
    assert r.classify_inquiry({}, "which accounts have I connected?") == "connection"
    assert r.classify_inquiry({}, "what is connected?") == "connection"


def test_services_referenced_teams_calendar_covers_teams_and_ms_calendar():
    keys = r._services_referenced("Do I have Teams calendar?")
    assert "microsoft_teams" in keys
    assert "outlook_calendar" in keys


# --- 2. follow-up interpretation -------------------------------------------

def test_correction_strips_framing_for_any_slot():
    """'I said Jagan' → 'Jagan' (a name), 'I meant tomorrow' → 'tomorrow' (a
    date), 'no, 3 PM' → '3 PM' (a time), 'actually Taj' → 'Taj'. The framing
    words are removed for EVERY slot, not just attendees."""
    cases = {
        "I said Jagan": "Jagan",
        "I meant tomorrow": "tomorrow",
        "no, 3 PM": "3 PM",
        "actually Taj": "Taj",
        "change it to the Interview": "the Interview",
    }
    for message, expected in cases.items():
        v = r.interpret_followup({}, message, intent="create_meeting")
        assert v["kind"] == r.CORRECTION, message
        assert v["value"] == expected, (message, v["value"])


def test_ordinal_selection_from_candidate_list():
    cands = ["Taj Shaik — taj@x.com", "Shaik Tajuddin — st@x.com"]
    assert r.interpret_followup({}, "first one", intent="create_meeting", candidates=cands)["index"] == 0
    assert r.interpret_followup({}, "the second one", intent="create_meeting", candidates=cands)["index"] == 1
    assert r.interpret_followup({}, "2", intent="create_meeting", candidates=cands)["index"] == 1


def test_confirmation_and_cancellation_and_plain_value():
    assert r.interpret_followup({}, "yes", intent="create_meeting")["confirm"] is True
    assert r.interpret_followup({}, "cancel", intent="create_meeting")["kind"] == r.CANCELLATION
    # A plain answer is left untouched (value == message) so extraction runs as before.
    v = r.interpret_followup({}, "tomorrow at 3pm for 45 minutes", intent="create_meeting")
    assert v["kind"] == r.SLOT_VALUE
    assert v["value"] == "tomorrow at 3pm for 45 minutes"


def test_unrelated_chat_is_new_intent_not_a_slot_value():
    for msg in ("What is cricket?", "Tell me a joke", "What does traffic alert mean?",
                "What is a traffic alert?"):
        assert r.looks_like_unrelated_chat(msg) is True
        assert r.interpret_followup({}, msg, intent="create_calendar_event")["kind"] == r.NEW_INTENT
    assert r.looks_like_unrelated_chat("hmm not sure honestly") is False
    assert r.looks_like_unrelated_chat("11") is False
    assert r.looks_like_unrelated_chat("what's on my calendar today") is False


def test_fresh_tool_request_mid_collection_is_new_intent():
    for msg in ("Show today's emails", "Show unread emails", "Search emails"):
        assert r.interpret_followup({}, msg, intent="create_calendar_event")["kind"] == r.NEW_INTENT
    # Bare slot answers stay slot values.
    assert r.interpret_followup({}, "11", intent="create_calendar_event")["kind"] == r.SLOT_VALUE


# --- 3. Conversation decision layer (classify_turn) ------------------------

def test_classify_turn_cancel_mid_collection():
    d = r.classify_turn({}, "never mind", mid_collection=True, intent="create_calendar_event")
    assert d["decision"] == r.CANCEL


def test_classify_turn_continue_slot_answer():
    d = r.classify_turn({}, "11", mid_collection=True, intent="create_calendar_event",
                       asked=["startTime"])
    assert d["decision"] == r.CONTINUE
    assert d["verdict"]["kind"] == r.SLOT_VALUE


def test_classify_turn_out_of_scope_unrelated():
    d = r.classify_turn({}, "What is cricket?", mid_collection=True,
                        intent="create_calendar_event")
    assert d["decision"] == r.OUT_OF_SCOPE


def test_classify_turn_new_request_show_emails():
    d = r.classify_turn({}, "Show today's emails", mid_collection=True,
                        intent="create_calendar_event")
    assert d["decision"] == r.NEW_REQUEST


def test_classify_turn_new_request_maps_address_while_pending():
    d = r.classify_turn(
        {},
        "What address is at latitude 12.9716 and longitude 77.5946?",
        mid_collection=True,
        pending_prompt="attendee_confirm",
        intent="create_calendar_event",
    )
    assert d["decision"] == r.NEW_REQUEST


def test_classify_turn_modify_active_correction():
    d = r.classify_turn({}, "no, 3 PM", mid_collection=True, intent="create_calendar_event",
                        asked=["startTime"])
    assert d["decision"] == r.MODIFY_ACTIVE
    assert d["verdict"]["kind"] == r.CORRECTION
    assert d["verdict"]["value"] == "3 PM"


def test_classify_turn_answer_pending_confirm():
    d = r.classify_turn({}, "yes", mid_collection=False, pending_prompt="conflict")
    assert d["decision"] == r.ANSWER_PENDING


def test_classify_turn_fresh_new_request_default():
    d = r.classify_turn({}, "schedule a meeting tomorrow at 4pm")
    assert d["decision"] == r.NEW_REQUEST


def test_classify_turn_general_query_connection():
    d = r.classify_turn({}, "Do I have Teams calendar?")
    assert d["decision"] == r.GENERAL_QUERY
    assert d["inquiry"] == "connection"


def test_classify_turn_modify_active_with_entity():
    d = r.classify_turn({}, "invite Shruthi", has_active_entity=True)
    assert d["decision"] == r.MODIFY_ACTIVE

    assert r.interpret_followup({}, "make it from 11", intent="create_calendar_event")["kind"] == r.CORRECTION


# --- 3. connection answers (live connection state) -------------------------

def _connect_microsoft(user, service_keys):
    """A live Microsoft connection granting the primary scope of each service."""
    scopes = []
    for key in service_keys:
        scopes.extend(scope_registry.required_scopes_for(key))
    account = ConnectedAccount(
        user_id=str(user.id),
        provider="microsoft",
        provider_account_id="ms-" + str(user.id),
        granted_scopes=scopes,
        connection_status="active",
        encrypted_refresh_token=crypto.encrypt("refresh"),
    )
    account.save()
    return account


def test_answer_connection_reports_not_connected(app, make_user):
    user = make_user()
    answer = r.answer_connection_inquiry(user, app.config, "Do I have Teams?")
    assert "Microsoft Teams" in answer
    assert "isn't connected" in answer


def test_answer_connection_reports_connected(app, make_user):
    user = make_user()
    _connect_microsoft(user, ["microsoft_teams"])
    answer = r.answer_connection_inquiry(user, app.config, "Do I have Teams?")
    assert answer == "Yes — Microsoft Teams is connected."


# --- 4. end-to-end wiring through collect() --------------------------------

def test_collect_answers_connection_question_without_touching_calendar(app, make_user):
    """'Do I have Teams calendar?' must be answered as a connection question,
    never routed to the calendar as a data lookup."""
    user = make_user()
    result = collect_service.collect(user, app.config, "Do I have Teams calendar?", state={})
    assert result["reply"] == "connection_status"
    assert result["matched"] is False
    assert "Microsoft Teams" in result["message"]


def test_collect_connection_question_reflects_live_state(app, make_user):
    user = make_user()
    _connect_microsoft(user, ["microsoft_teams", "outlook_calendar"])
    result = collect_service.collect(user, app.config, "Do I have Teams calendar?", state={})
    assert result["reply"] == "connection_status"
    assert "Microsoft Teams is connected" in result["message"]
    assert "Outlook Calendar is connected" in result["message"]


def test_collect_teams_calendar_data_question_is_not_a_connection_answer(app, make_user):
    """The near-miss: 'What's on my Teams calendar today?' is a DATA request and
    must not be answered as a connection question."""
    user = make_user()
    result = collect_service.collect(user, app.config, "What's on my Teams calendar today?", state={})
    assert result.get("reply") != "connection_status"


def test_collect_correction_applies_to_a_non_attendee_slot(app, make_user):
    """A correction while collecting a title fills the title with the corrected
    value ('The Interview'), not the literal reply ('I meant the Interview') —
    the all-slots generalisation of correction handling."""
    user = make_user()
    state = {
        "intent": "create_calendar_event",
        "collected": {"startDate": "2026-07-25", "startTime": "15:00"},
        "asked": ["title"],
    }
    result = collect_service.collect(user, app.config, "I meant the Interview", state)
    title = result["collected"]["title"]
    assert "interview" in title.lower()
    assert "meant" not in title.lower()
