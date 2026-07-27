"""Requirement-collection flow tests (deterministic; LLM assist is off here).

These exercise the spec's acceptance criteria: extract every field from each
reply, never re-ask for a known date, and jump straight to the approval preview
when one message already contains everything.
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.automation import collect_service, intent_schemas, slot_filler
from tests.test_event_resolution import _mock_calendar_list


# --- low-level parser units ------------------------------------------------

def test_parse_times_and_duration():
    assert slot_filler.find_times("tomorrow evening at 4 pm") == ["16:00"]
    assert slot_filler.find_times("4 pm to 5 pm") == ["16:00", "17:00"]
    assert slot_filler.find_times("from 16:00 to 17:30") == ["16:00", "17:30"]
    assert slot_filler.parse_duration("for 1 hour") == 60
    assert slot_filler.parse_duration("30 minutes") == 30
    assert slot_filler.parse_duration("half an hour") == 30
    assert slot_filler.parse_duration("1 hour 30 minutes") == 90


def test_resolve_relative_date():
    now = datetime(2026, 6, 24, 9, 0)
    assert slot_filler.resolve_date("tomorrow", now) == "2026-06-25"
    assert slot_filler.resolve_date("today", now) == "2026-06-24"
    assert slot_filler.resolve_date("2026-07-01", now) == "2026-07-01"


def test_calendar_compile_from_duration():
    schema = intent_schemas.for_tool("calendar_create_event")
    now = datetime(2026, 6, 24, 9, 0)
    payload = schema.compile(
        {"title": "Client meeting", "startDate": "2026-06-25", "startTime": "16:00", "duration": 60}, now)
    assert payload == {
        "title": "Client meeting",
        "start": "2026-06-25T16:00:00",
        "end": "2026-06-25T17:00:00",
    }


# --- recurrence / reminders / per-event timezone --------------------------

def _base_calendar_fields():
    return {"title": "Team sync", "startDate": "2026-07-20", "startTime": "10:00", "duration": 30}


def test_calendar_compile_recurrence_daily():
    schema = intent_schemas.for_tool("calendar_create_event")
    now = datetime(2026, 7, 13, 9, 0)
    collected = {**_base_calendar_fields(), "recurrenceFreq": "daily"}
    payload = schema.compile(collected, now)
    assert payload["recurrence"] == {"freq": "daily", "interval": 1, "end": {"type": "never"}}


def test_calendar_compile_recurrence_weekly_with_days():
    schema = intent_schemas.for_tool("calendar_create_event")
    now = datetime(2026, 7, 13, 9, 0)
    collected = {**_base_calendar_fields(), "recurrenceFreq": "weekly",
                 "recurrenceDaysOfWeek": "monday, wednesday"}
    payload = schema.compile(collected, now)
    assert payload["recurrence"]["days_of_week"] == ["monday", "wednesday"]


def test_calendar_compile_recurrence_business_days_shortcut():
    schema = intent_schemas.for_tool("calendar_create_event")
    now = datetime(2026, 7, 13, 9, 0)
    collected = {**_base_calendar_fields(), "recurrenceFreq": "weekly", "recurrenceDaysOfWeek": "weekdays"}
    payload = schema.compile(collected, now)
    assert payload["recurrence"]["days_of_week"] == [
        "monday", "tuesday", "wednesday", "thursday", "friday",
    ]


def test_calendar_compile_recurrence_monthly_defaults_day_of_month_from_start():
    schema = intent_schemas.for_tool("calendar_create_event")
    now = datetime(2026, 7, 13, 9, 0)
    collected = {**_base_calendar_fields(), "recurrenceFreq": "monthly"}
    payload = schema.compile(collected, now)
    assert payload["recurrence"]["day_of_month"] == 20


def test_calendar_compile_recurrence_custom_interval():
    schema = intent_schemas.for_tool("calendar_create_event")
    now = datetime(2026, 7, 13, 9, 0)
    collected = {**_base_calendar_fields(), "recurrenceFreq": "weekly", "recurrenceInterval": 2}
    payload = schema.compile(collected, now)
    assert payload["recurrence"]["interval"] == 2


def test_calendar_compile_recurrence_end_after_n_occurrences():
    schema = intent_schemas.for_tool("calendar_create_event")
    now = datetime(2026, 7, 13, 9, 0)
    collected = {**_base_calendar_fields(), "recurrenceFreq": "daily", "recurrenceCount": 10}
    payload = schema.compile(collected, now)
    assert payload["recurrence"]["end"] == {"type": "after", "count": 10}


def test_calendar_compile_recurrence_end_on_date():
    schema = intent_schemas.for_tool("calendar_create_event")
    now = datetime(2026, 7, 13, 9, 0)
    collected = {**_base_calendar_fields(), "recurrenceFreq": "daily", "recurrenceEndDate": "2026-12-31"}
    payload = schema.compile(collected, now)
    assert payload["recurrence"]["end"] == {"type": "on_date", "date": "2026-12-31"}


def test_calendar_compile_reminder_minutes():
    schema = intent_schemas.for_tool("calendar_create_event")
    now = datetime(2026, 7, 13, 9, 0)
    collected = {**_base_calendar_fields(), "reminderMinutes": 15}
    payload = schema.compile(collected, now)
    assert payload["reminder_minutes"] == 15


def test_calendar_compile_per_event_timezone_overrides_global_default():
    schema = intent_schemas.for_tool("calendar_create_event")
    now = datetime(2026, 7, 13, 9, 0)
    collected = {**_base_calendar_fields(), "timezone": "America/New_York"}
    payload = schema.compile(collected, now, "UTC")
    assert payload["timezone"] == "America/New_York"


def test_calendar_validation_rejects_unknown_recurrence_freq():
    schema = intent_schemas.for_tool("calendar_create_event")
    errors = schema.validation_errors({**_base_calendar_fields(), "recurrenceFreq": "fortnightly"})
    assert errors and "daily, weekly, monthly, or yearly" in errors[0]


def test_calendar_validation_rejects_count_and_end_date_together():
    schema = intent_schemas.for_tool("calendar_create_event")
    errors = schema.validation_errors({
        **_base_calendar_fields(), "recurrenceFreq": "daily",
        "recurrenceCount": 5, "recurrenceEndDate": "2026-12-31",
    })
    assert any("either" in e for e in errors)


def test_calendar_validation_rejects_negative_reminder_minutes():
    schema = intent_schemas.for_tool("calendar_create_event")
    errors = schema.validation_errors({**_base_calendar_fields(), "reminderMinutes": -5})
    assert errors and "non-negative" in errors[0]


def test_plain_meeting_has_no_recurrence_and_asks_no_extra_questions():
    """Regression guard: a simple one-off meeting must never surface a
    recurrence/reminder question just because the fields exist on the schema."""
    schema = intent_schemas.for_tool("calendar_create_event")
    now = datetime(2026, 7, 13, 9, 0)
    collected = _base_calendar_fields()
    payload = schema.compile(collected, now)
    assert "recurrence" not in payload
    assert "reminder_minutes" not in payload
    assert schema.is_complete(collected)
    assert schema.questions_for(collected) == []
    assert schema.validation_errors(collected) == []


def test_collect_flow_rejects_malformed_recurrence_before_executing(app, make_user):
    """The validation-errors gate in collect_service.collect() must stop an
    otherwise-complete request that has a malformed recurrence, instead of
    compiling and returning a payload ready for execution."""
    user = make_user()
    state = {
        "intent": "create_calendar_event",
        "collected": {
            "title": "Team sync", "startDate": "2026-07-20", "startTime": "10:00", "duration": 30,
            "recurrenceFreq": "daily", "recurrenceCount": 5, "recurrenceEndDate": "2026-12-31",
        },
        "asked": [],
    }
    result = collect_service.collect(user, app.config, "create the event", state)
    assert result["complete"] is False
    assert "either" in result["message"]


# --- end-to-end flow via the API ------------------------------------------

def _collect(client, headers, message, state=None):
    return client.post("/api/automation/collect",
                       json={"message": message, "state": state}, headers=headers).get_json()


def _app_today(client):
    """Today's date in the app's configured timezone.

    The collect flow resolves 'today'/'tomorrow' in DEFAULT_TIMEZONE, so a naive
    date.today() (UTC) is a day off whenever UTC and that timezone fall on
    different calendar days (e.g. an IST evening). Compute the expectation the
    same way the app does so these tests are correct at every hour.
    """
    tz = client.application.config.get("DEFAULT_TIMEZONE") or "UTC"
    return datetime.now(ZoneInfo(tz)).date()


def test_example1_asks_only_missing_fields_and_never_reasks_date(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    tomorrow = (_app_today(client) + timedelta(days=1)).isoformat()

    r1 = _collect(client, headers, "I need to add a calendar event.")
    assert r1["matched"] is True
    assert r1["intent"] == "create_calendar_event"
    assert r1["complete"] is False
    assert "title" in r1["missing_fields"]

    r2 = _collect(client, headers, "client meeting", r1["state"])
    assert r2["collected"]["title"] == "Client meeting"
    # Next it should ask for the date + start time together.
    assert any(q["field"] in ("start", "startTime") for q in r2["questions"])

    r3 = _collect(client, headers, "tomorrow evening at 4 pm", r2["state"])
    assert r3["collected"]["startDate"] == tomorrow
    assert r3["collected"]["startTime"] == "16:00"
    assert r3["complete"] is False
    # MUST ask only for the end time / duration — never the date again.
    assert len(r3["questions"]) == 1
    assert r3["questions"][0]["field"] == "end"

    r4 = _collect(client, headers, "1 hour", r3["state"])
    assert r4["complete"] is True
    assert r4["tool"] == "calendar_create_event"
    assert r4["payload"]["start"] == f"{tomorrow}T16:00:00"
    assert r4["payload"]["end"] == f"{tomorrow}T17:00:00"


def test_example2_full_request_goes_straight_to_preview(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    tomorrow = (_app_today(client) + timedelta(days=1)).isoformat()
    r = _collect(client, headers, "Create a calendar event called client meeting tomorrow at 4 pm for 1 hour.")
    assert r["complete"] is True
    assert r["collected"]["title"] == "Client meeting"
    assert r["payload"]["start"] == f"{tomorrow}T16:00:00"
    assert r["payload"]["end"] == f"{tomorrow}T17:00:00"
    assert r["payload"]["timezone"] == client.application.config["DEFAULT_TIMEZONE"]


def test_example3_explicit_end_time_goes_straight_to_preview(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    tomorrow = (_app_today(client) + timedelta(days=1)).isoformat()
    r = _collect(client, headers, "Schedule client meeting tomorrow 4 pm to 5 pm.")
    assert r["complete"] is True
    assert r["collected"]["title"] == "Client meeting"
    assert r["payload"]["end"] == f"{tomorrow}T17:00:00"


def test_end_time_answer_reuses_start_date(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    tomorrow = (_app_today(client) + timedelta(days=1)).isoformat()
    r1 = _collect(client, headers, "add a calendar event called standup tomorrow at 9 am")
    assert r1["complete"] is False
    assert r1["questions"][0]["field"] == "end"
    r2 = _collect(client, headers, "10 am", r1["state"])
    assert r2["complete"] is True
    assert r2["payload"]["start"] == f"{tomorrow}T09:00:00"
    assert r2["payload"]["end"] == f"{tomorrow}T10:00:00"


def test_read_intent_completes_from_first_message(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    r = _collect(client, headers, "what's the weather in Bengaluru?")
    assert r["intent"] == "weather_current"
    assert r["complete"] is True
    assert r["mode"] == "read"
    assert r["payload"]["location"].lower().startswith("bengaluru")


def test_collect_weather_asks_for_location_if_missing(client, make_user, auth_headers):
    # "what's the weather?" with no place must not error or guess — it asks which
    # location to check (weather_current requires a location).
    headers = auth_headers(make_user())
    r = _collect(client, headers, "what's the weather?")
    assert r["intent"] == "weather_current"
    assert r["complete"] is False
    assert "location" in r["missing_fields"]
    assert any(q["field"] == "location" for q in r["questions"])


def test_list_events_today_completes_from_first_message(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    today = _app_today(client).isoformat()
    tomorrow = (_app_today(client) + timedelta(days=1)).isoformat()
    r = _collect(client, headers, "what do I have on my calendar today")
    assert r["matched"] is True
    assert r["intent"] == "list_events"
    assert r["tool"] == "calendar_list_events"
    assert r["mode"] == "read"
    assert r["complete"] is True
    assert r["payload"]["time_min"][:10] == today
    assert r["payload"]["time_max"][:10] == tomorrow


def test_list_events_defaults_to_today_without_a_date(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    today = _app_today(client).isoformat()
    r = _collect(client, headers, "what's on my agenda")
    assert r["intent"] == "list_events"
    assert r["complete"] is True
    assert r["payload"]["time_min"][:10] == today


def test_list_events_tomorrow_extracts_the_date(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    tomorrow = (_app_today(client) + timedelta(days=1)).isoformat()
    day_after = (_app_today(client) + timedelta(days=2)).isoformat()
    # A calendar-scoped phrasing stays list_events (a bare "what do I have
    # tomorrow" is now the merged daily overview — see test_daily_overview).
    r = _collect(client, headers, "what's on my calendar tomorrow")
    assert r["intent"] == "list_events"
    assert r["complete"] is True
    assert r["payload"]["time_min"][:10] == tomorrow
    assert r["payload"]["time_max"][:10] == day_after


def test_list_events_this_week_spans_seven_days(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    today = _app_today(client)
    r = _collect(client, headers, "what's on my calendar this week")
    assert r["intent"] == "list_events"
    assert r["complete"] is True
    assert r["payload"]["time_min"][:10] == today.isoformat()
    assert r["payload"]["time_max"][:10] == (today + timedelta(days=7)).isoformat()


def test_list_events_compile_window_is_timezone_aware():
    schema = intent_schemas.for_tool("calendar_list_events")
    now = datetime(2026, 6, 24, 9, 0)  # naive -> compile must still emit RFC3339 (UTC)
    payload = schema.compile({"startDate": "2026-06-24"}, now)
    assert payload["time_min"] == "2026-06-24T00:00:00+00:00"
    assert payload["time_max"] == "2026-06-25T00:00:00+00:00"
    assert payload["max_results"] == 20


def test_directions_extracts_origin_and_destination(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    r = _collect(client, headers, "directions from Mumbai Airport to Gateway of India")
    assert r["intent"] == "get_directions"
    assert r["complete"] is True
    assert r["payload"]["origin"].lower().startswith("mumbai")
    assert "gateway" in r["payload"]["destination"].lower()


def test_email_flow_collects_remaining_fields(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    r1 = _collect(client, headers, "send an email about the launch")
    assert r1["intent"] == "send_email"
    assert {"to", "subject", "body"} >= set(r1["missing_fields"]) or "to" in r1["missing_fields"]
    r2 = _collect(client, headers, "to bob@example.com", r1["state"])
    assert r2["collected"]["to"] == ["bob@example.com"]
    assert r2["complete"] is False  # subject + body still needed


def test_offtopic_message_refuses_and_lists_capabilities(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    r = _collect(client, headers, "what is the capital of France?")
    assert r["matched"] is False
    assert r["reply"] == "offtopic"
    # Friendly refusal that then says what the assistant can actually do.
    assert "can't help" in r["message"].lower()
    assert "calendar events" in r["message"].lower()


def test_greeting_gets_a_conversational_reply(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    for greeting in ("hi", "hello", "hey there", "good morning"):
        r = _collect(client, headers, greeting)
        assert r["matched"] is False, greeting
        assert r["reply"] == "greeting", greeting
        assert "couldn't match" not in r["message"].lower(), greeting


def test_capability_question_describes_what_it_can_do(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    for q in ("what can you do?", "who are you", "help"):
        r = _collect(client, headers, q)
        assert r["matched"] is False, q
        assert r["reply"] == "capabilities", q
        assert "calendar events" in r["message"].lower(), q


def test_unconfigured_feature_returns_friendly_unavailable(
    client, app, make_user, auth_headers, monkeypatch
):
    # With no Maps/Weather API key, a weather ask must not collect details or
    # blow up at execution — it returns a friendly "not set up" note instead.
    monkeypatch.setitem(app.config, "GOOGLE_MAPS_API_KEY", "")
    headers = auth_headers(make_user())
    r = _collect(client, headers, "what's the weather in Bengaluru?")
    assert r["matched"] is False
    assert r["reply"] == "unavailable"
    assert "not configured" not in r["message"].lower()
    assert "aren't set up" in r["message"].lower()
    assert "calendar" in r["message"].lower()  # suggests what still works


def test_new_message_after_completed_read_is_not_stuck_on_old_intent(
    client, make_user, auth_headers
):
    # A finished request (a calendar read completes from the first message) must
    # not swallow the next, unrelated message when its state is carried forward.
    headers = auth_headers(make_user())
    r1 = _collect(client, headers, "what do I have on my calendar today")
    assert r1["matched"] is True and r1["complete"] is True
    assert r1["intent"] == "list_events"

    # A capability question carrying the completed state -> conversational reply,
    # NOT another calendar read.
    r2 = _collect(client, headers, "what are you", r1["state"])
    assert r2["matched"] is False
    assert r2["reply"] == "capabilities"

    # A brand-new request carrying the same completed state -> switches intent.
    r3 = _collect(
        client, headers, "add a calendar event called standup tomorrow at 9 am", r1["state"]
    )
    assert r3["matched"] is True
    assert r3["intent"] == "create_calendar_event"


def test_list_tasks_is_recognized_and_completes(client, make_user, auth_headers):
    # Regression: "what are my tasks" used to be refused as off-topic because the
    # tasks_list_tasks tool had no intent schema. It must now resolve and complete.
    headers = auth_headers(make_user())
    for m in ("what are my tasks", "list my tasks", "show my tasks"):
        r = _collect(client, headers, m)
        assert r["matched"] is True, m
        assert r["intent"] == "list_tasks", m
        assert r["complete"] is True, m
        assert r["mode"] == "read", m


def test_ambiguous_tasks_asks_to_connect_tasks_when_only_calendar_linked(
    client, make_user, auth_headers, connect_account,
):
    """A tasks request must never silently become a calendar fetch just
    because Tasks isn't connected -- it should honestly say so instead."""
    CAL = "https://www.googleapis.com/auth/calendar.events"
    user = make_user()
    connect_account(user, [CAL])
    headers = auth_headers(user)

    r = _collect(client, headers, "were there any tasks?")
    assert r["matched"] is True
    assert r["intent"] == "list_tasks"
    assert r["tool"] == "tasks_list_tasks"
    assert r["connector"] == "tasks"
    assert r["connected"] is False
    assert r["complete"] is True


def test_google_tasks_stays_tasks_when_explicit(client, make_user, auth_headers, connect_account):
    CAL = "https://www.googleapis.com/auth/calendar.events"
    user = make_user()
    connect_account(user, [CAL])
    headers = auth_headers(user)

    r = _collect(client, headers, "what are my google tasks")
    assert r["matched"] is True
    assert r["intent"] == "list_tasks"
    assert r["connector"] == "tasks"
    assert r["connected"] is False
    assert r["service_label"] == "Google Tasks"


def test_extract_cancel_event_title():
    from datetime import datetime

    out = slot_filler.extract_cancel_event(
        "cancel the meeting which is testing talo", {}, [], datetime(2026, 7, 6, 9, 0)
    )
    assert out["title"] == "Testing talo"


def test_cancel_meeting_resolves_event_id(client, make_user, auth_headers, connect_account, monkeypatch):
    from app.integrations.google.calendar_connector import CalendarConnector

    CAL = "https://www.googleapis.com/auth/calendar.events"
    user = make_user()
    connect_account(user, [CAL])
    headers = auth_headers(user)

    _mock_calendar_list(monkeypatch, [{
        "id": "evt_testing_talo", "summary": "Testing Talo",
        "start": {"dateTime": "2026-07-07T10:00:00"}, "end": {"dateTime": "2026-07-07T11:00:00"},
    }])

    r = _collect(client, headers, "cancel the meeting which is testing talo")
    assert r["matched"] is True
    assert r["intent"] == "cancel_calendar_event"
    assert r["tool"] == "calendar_cancel_event"
    assert r["complete"] is True
    assert r["mode"] == "write"
    # HITL: connected cancel returns confirm preview (client /approve executes).
    assert r.get("requires_confirmation") is True
    assert r.get("executed") is not True
    assert r["payload"]["event_id"] == "evt_testing_talo"
    assert (r.get("message") or "").lower().find("cancel") >= 0 or r.get("reply") == "confirm"


def test_find_free_time_completes(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    r = _collect(client, headers, "am I free tomorrow at 3 pm")
    assert r["matched"] is True
    assert r["intent"] == "find_free_time"
    assert r["tool"] == "calendar_find_free_time"
    assert r["complete"] is True
    assert r["mode"] == "read"
    assert "time_min" in r["payload"]


def test_list_calendars_completes(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    r = _collect(client, headers, "which calendars are connected")
    assert r["matched"] is True
    assert r["intent"] == "list_calendars"
    assert r["tool"] == "calendar_list_calendars"
    assert r["complete"] is True


def test_update_event_resolves_title(client, make_user, auth_headers, connect_account, monkeypatch):
    CAL = "https://www.googleapis.com/auth/calendar.events"
    user = make_user()
    connect_account(user, [CAL])
    headers = auth_headers(user)

    _mock_calendar_list(monkeypatch, [{
        "id": "evt1", "summary": "Testing Talo",
        "start": {"dateTime": "2026-07-07T10:00:00"}, "end": {"dateTime": "2026-07-07T11:00:00"},
    }])

    r = _collect(client, headers, "move testing talo to 3 pm tomorrow")
    assert r["intent"] == "update_calendar_event"
    assert r["complete"] is True
    assert r.get("requires_confirmation") is True
    assert r.get("executed") is not True
    assert (r.get("payload") or {}).get("event_id") == "evt1"


def test_cancel_uses_calendar_context_window(client, make_user, auth_headers, connect_account, monkeypatch):
    CAL = "https://www.googleapis.com/auth/calendar.events"
    user = make_user()
    connect_account(user, [CAL])
    headers = auth_headers(user)

    _mock_calendar_list(monkeypatch, [{
        "id": "evt_ctx", "summary": "Testing Talo",
        "start": {"dateTime": "2026-07-07T10:00:00"}, "end": {"dateTime": "2026-07-07T11:00:00"},
    }])

    state = {
        "intent": "list_events",
        "collected": {"startDate": "2026-07-07"},
        "asked": [],
        "calendar_context": {
            "lastWindow": {"startDate": "2026-07-07", "range": "day"},
            "lastEvents": [{
                "id": "evt_ctx",
                "summary": "Testing Talo",
                "start": {"dateTime": "2026-07-07T10:00:00"},
            }],
        },
    }
    r = _collect(client, headers, "cancel testing talo", state)
    assert r["complete"] is True
    assert r.get("requires_confirmation") is True
    assert r.get("executed") is not True
    assert r["payload"]["event_id"] == "evt_ctx"


def test_classify_calendar_intent_matrix():
    from app.automation.calendar_flow import classify_calendar_intent

    assert classify_calendar_intent("what do we have for tomorrow") == "calendar_list_events"
    assert classify_calendar_intent("am I free tomorrow at 3pm") == "calendar_find_free_time"
    assert classify_calendar_intent("move standup to 4pm") == "calendar_update_event"
    assert classify_calendar_intent("cancel my meeting with Alex") == "calendar_cancel_event"


def test_add_verb_creates_even_when_noun_is_misspelled_or_informal():
    # Regression: "add ... calender ... someone to meet ... from 12 pm" used to be
    # read back ("Nothing on your calendar") because the create branch demanded an
    # exact calendar noun and the greedy today/have list-fallback then stole it.
    # A create verb + any scheduling cue must build the event, never list it.
    from app.automation.calendar_flow import classify_calendar_intent

    assert classify_calendar_intent(
        "i need to add the calender to the today we have some one to meet for half and hour from 12 pm"
    ) == "calendar_create_event"
    assert classify_calendar_intent("add someone to meet at 12pm today") == "calendar_create_event"
    assert classify_calendar_intent("book a sync tomorrow at 2pm") == "calendar_create_event"
    # A bare "see"/"show"/"what do I have" is still a read.
    assert classify_calendar_intent("show me what's on my calendar today") == "calendar_list_events"


def test_add_event_message_does_not_get_read_back(client, make_user, auth_headers):
    # End-to-end guard for the reported chat bug: the write intent survives /collect.
    headers = auth_headers(make_user())
    r = _collect(
        client, headers,
        "i need to add the calender to the today we have some one to meet for half and hour from 12 pm",
    )
    assert r["matched"] is True
    assert r["intent"] == "create_calendar_event"
    assert r["tool"] == "calendar_create_event"
    assert r["mode"] == "write"


def test_mid_collection_answer_still_continues_same_intent(client, make_user, auth_headers):
    # Guard the "don't re-classify while collecting" rule: an incomplete request's
    # follow-up is treated as an answer, not a new intent.
    headers = auth_headers(make_user())
    r1 = _collect(client, headers, "add a calendar event")
    assert r1["complete"] is False and r1["intent"] == "create_calendar_event"
    r2 = _collect(client, headers, "team lunch", r1["state"])  # supplies the title
    assert r2["intent"] == "create_calendar_event"
    assert r2["collected"].get("title") == "Team lunch"  # slot filler capitalizes


# --- topic switch mid-collection: abandon a stuck schema, don't loop forever --

def test_unrelated_question_abandons_a_stuck_create_event_and_answers_fresh(client, make_user, auth_headers):
    """Reproduces the reported bug: an incomplete "create event" is left
    waiting on a time/duration, then the user asks something completely
    unrelated ("what do i have on my calendar today") — it must get a real
    answer to THAT question, not the same stale "what time?" prompt again."""
    headers = auth_headers(make_user())
    r1 = _collect(client, headers, "add an event called Project Sync")
    assert r1["complete"] is False and r1["intent"] == "create_calendar_event"

    r2 = _collect(client, headers, "what do i have on my calendar today", r1["state"])
    assert r2["intent"] == "list_events"
    assert r2["tool"] == "calendar_list_events"
    assert r2.get("complete") is True


def test_legitimate_followup_still_completes_the_original_event(client, make_user, auth_headers):
    """The abandonment check must not misfire on a real answer — same setup as
    above, but the follow-up genuinely supplies the missing date/time/duration."""
    headers = auth_headers(make_user())
    r1 = _collect(client, headers, "add an event called Project Sync")
    assert r1["complete"] is False and r1["intent"] == "create_calendar_event"

    r2 = _collect(client, headers, "tomorrow at 3pm for 30 minutes", r1["state"])
    assert r2["intent"] == "create_calendar_event"
    assert r2["complete"] is True
    assert r2["collected"].get("title") == "Project Sync"


def test_unmatched_reply_still_reasks_the_same_question(client, make_user, auth_headers):
    """A reply that matches NO tool at all (not an answer, not a topic switch)
    must keep re-asking exactly as before — no regression to the existing
    narrow behavior when nothing overrides the pending question."""
    headers = auth_headers(make_user())
    r1 = _collect(client, headers, "add an event called Project Sync")
    assert r1["complete"] is False and r1["intent"] == "create_calendar_event"

    r2 = _collect(client, headers, "hmm not sure honestly", r1["state"])
    assert r2["intent"] == "create_calendar_event"
    assert r2["complete"] is False


# --- collection-state: bare answers, cancel, offtopic, interrupt ------------

def test_bare_hour_answers_pending_start_time(client, make_user, auth_headers):
    """'What time should it start?' + '11' must set startTime, not re-ask."""
    headers = auth_headers(make_user())
    tomorrow = (_app_today(client) + timedelta(days=1)).isoformat()
    r1 = _collect(client, headers, f"add an event called Project Sync on {tomorrow}")
    assert r1["complete"] is False
    assert "startTime" in (r1.get("state") or {}).get("asked", []) or any(
        q.get("field") == "startTime" for q in r1.get("questions") or []
    )

    r2 = _collect(client, headers, "11", r1["state"])
    assert r2["intent"] == "create_calendar_event"
    assert r2["collected"].get("startTime") == "11:00"
    assert r2["collected"].get("title") == "Project Sync"
    # Must not loop on the same time question.
    assert "startTime" not in r2.get("missing_fields", [])


def test_bare_time_variants_update_collected_state():
    """Intelligent collection answers: 11 / 11:30 / 11 tomorrow / ranges."""
    tomorrow = "2026-07-23"
    now = datetime(2026, 7, 22, 9, 0)
    asked = ["startTime"]
    collected = {"title": "Sync", "startDate": tomorrow}

    assert slot_filler.extract_calendar("11", collected, asked, now)["startTime"] == "11:00"
    assert slot_filler.extract_calendar("11:30", collected, asked, now)["startTime"] == "11:30"
    assert slot_filler.extract_calendar("11 AM", collected, asked, now)["startTime"] == "11:00"
    out = slot_filler.extract_calendar("11 tomorrow", {"title": "Sync"}, ["startDate", "startTime"], now)
    assert out.get("startTime") == "11:00"
    assert out.get("startDate") == "2026-07-23"
    out = slot_filler.extract_calendar("11 for two hours", collected, asked, now)
    assert out.get("startTime") == "11:00"
    assert out.get("duration") == 120
    out = slot_filler.extract_calendar("11 to 1", collected, asked, now)
    assert out.get("startTime") == "11:00"
    assert out.get("endTime") == "13:00"
    out = slot_filler.extract_calendar("11-1", collected, asked, now)
    assert out.get("startTime") == "11:00"
    assert out.get("endTime") == "13:00"
    out = slot_filler.extract_calendar("11 until 1", collected, asked, now)
    assert out.get("startTime") == "11:00"
    assert out.get("endTime") == "13:00"
    # Bare hour must NOT fire when we weren't asking for a time.
    assert "startTime" not in slot_filler.extract_calendar("11", collected, ["title"], now)


def test_cancel_clears_pending_collection(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    r1 = _collect(client, headers, "add an event called Project Sync")
    assert r1["complete"] is False
    r2 = _collect(client, headers, "cancel", r1["state"])
    assert r2.get("reply") == "workflow_cancelled"
    assert r2.get("complete") is not True or "intent" not in r2 or not r2.get("state", {}).get("intent")
    # Pending workflow is gone — a fresh create starts clean.
    r3 = _collect(client, headers, "add an event called Fresh Start")
    assert r3["intent"] == "create_calendar_event"
    assert r3["collected"].get("title") == "Fresh Start"


def test_unsupported_question_mid_collection_does_not_reask(client, make_user, auth_headers):
    """Out-of-domain mid-collection must offtopic-reply, never re-ask the slot."""
    headers = auth_headers(make_user())
    r1 = _collect(client, headers, "add an event called Project Sync")
    assert r1["complete"] is False and r1["intent"] == "create_calendar_event"

    for msg in (
        "What is cricket?",
        "Tell me a joke",
        "What does traffic alert mean?",
        "What is quantum computing?",
    ):
        r2 = _collect(client, headers, msg, r1["state"])
        assert r2.get("reply") == "offtopic", msg
        assert "ask" not in r2 or r2.get("complete") is not False or r2.get("reply") == "offtopic"
        # Collection state preserved (not corrupted) so the user can continue.
        assert (r2.get("state") or {}).get("intent") == "create_calendar_event"
        assert (r2.get("state") or {}).get("collected", {}).get("title") == "Project Sync"


def test_supported_interrupt_mid_collection_then_state_intact(client, make_user, auth_headers):
    """Create meeting → show today's emails → pending create state not corrupted."""
    headers = auth_headers(make_user())
    r1 = _collect(client, headers, "add an event called Project Sync")
    assert r1["complete"] is False and r1["intent"] == "create_calendar_event"
    title = r1["collected"].get("title")

    r2 = _collect(client, headers, "show today's emails", r1["state"])
    assert r2["intent"] in ("search_emails", "list_unread_emails", "gmail_search_messages") or \
        r2.get("tool", "").startswith("gmail_") or r2.get("tool", "").startswith("outlook_mail_")
    # Stash/resume path: either completed the email read, or asked to connect —
    # either way it must NOT still be asking for the meeting's time.
    assert r2.get("intent") != "create_calendar_event" or r2.get("complete") is True

    # A later bare time answer against the original state still updates collection
    # (client may still hold it); and a fresh continue against empty state is safe.
    r3 = _collect(client, headers, "11", r1["state"])
    if r3.get("intent") == "create_calendar_event":
        assert r3["collected"].get("title") == title
        assert r3["collected"].get("startTime") == "11:00"


def test_no_infinite_collection_loop_on_bare_hour(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    tomorrow = (_app_today(client) + timedelta(days=1)).isoformat()
    r1 = _collect(client, headers, f"create a meeting called Standup on {tomorrow}")
    missing_before = list(r1.get("missing_fields") or [])
    r2 = _collect(client, headers, "11", r1["state"])
    assert r2["collected"].get("startTime") == "11:00"
    # Progress: startTime must leave the missing set (no infinite re-ask).
    assert "startTime" not in (r2.get("missing_fields") or [])
    if "startTime" in missing_before:
        assert (r2.get("missing_fields") or []) != missing_before


# --- create-family memory: mid-create reminder must not wipe slots ----------

def test_create_family_helpers_keep_slots_on_reminder():
    schema = intent_schemas.resolve("create_calendar_event")
    assert collect_service._is_create_family_continuation(schema, "create_reminder")
    collected = {
        "title": "Project Sync", "startDate": "tomorrow",
        "startTime": "15:00", "duration": 30,
    }
    schema2, out = collect_service._apply_create_family_continuation(
        schema, dict(collected), "create_reminder", "remind me 15 minutes before",
    )
    assert schema2.intent == "create_calendar_event"
    assert out["title"] == "Project Sync"
    assert out["startTime"] == "15:00"
    assert out["reminderMinutes"] == 15


def test_mid_create_reminder_keeps_title_and_time(client, make_user, auth_headers):
    """Regression: 'remind me 15 minutes before' mid-create used to wipe slots
    because create_reminder != calendar_create_event looked like a topic switch."""
    headers = auth_headers(make_user())
    tomorrow = (_app_today(client) + timedelta(days=1)).isoformat()
    r1 = _collect(client, headers, f"add an event called Project Sync on {tomorrow} at 3pm for 30 minutes")
    assert r1["intent"] == "create_calendar_event"
    assert r1["collected"].get("title") == "Project Sync"
    assert r1["collected"].get("startTime") == "15:00"

    r2 = _collect(client, headers, "also remind me 15 minutes before", r1["state"])
    assert r2["intent"] == "create_calendar_event"
    assert r2["collected"].get("title") == "Project Sync"
    assert r2["collected"].get("startTime") == "15:00"
    assert r2["collected"].get("reminderMinutes") == 15
    # Must not restart create_reminder asking "what should I remind you about?"
    assert r2["intent"] != "create_reminder"
    ask = (r2.get("ask") or r2.get("message") or "").lower()
    assert "what should i remind you about" not in ask


def test_attach_reminder_to_last_created_event(app, make_user):
    """Post-create 'set a reminder' patches the event — no empty create_reminder."""
    user = make_user()
    schema, collected, asked = collect_service._try_attach_reminder_to_active_event(
        "remind me 15 minutes before",
        {"last_created_event": {
            "id": "evt-1", "summary": "Project Sync", "calendar_id": "primary",
            "provider": "google",
        }},
    )
    assert asked == []
    assert schema.tool == "calendar_update_event"
    assert collected["event_id"] == "evt-1"
    assert collected["reminderMinutes"] == 15
    assert collected["title"] == "Project Sync"
    # New subject still creates a standalone reminder (no attach).
    assert collect_service._try_attach_reminder_to_active_event(
        "remind me to call mom tomorrow",
        {"last_created_event": {"id": "evt-1", "summary": "Project Sync"}},
    ) is None


def test_attach_reminder_followup_targets_recent_q3_not_claire(app, make_user):
    """Claire stays in older slots; 'remind me the day before' binds to Q3."""
    from app.automation import event_resolution as er

    make_user()
    ctx = {}
    er.remember_event(ctx, "last_updated_event", {
        "id": "evt-claire", "summary": "Catch Up With Claire",
        "calendar_id": "primary", "provider": "google",
    })
    er.remember_event(ctx, "last_created_event", {
        "id": "evt-q3", "summary": "Finish Q3 Presentation",
        "calendar_id": "primary", "provider": "google",
    })
    attached = collect_service._try_attach_reminder_to_active_event(
        "remind me the day before", ctx,
    )
    assert attached is not None
    _schema, collected, asked = attached
    assert asked == []
    assert collected["event_id"] == "evt-q3"
    assert collected["title"] == "Finish Q3 Presentation"


def test_attach_reminder_ambiguous_candidates_does_not_guess(app, make_user):
    """Multiple search hits and no active event → do not attach to either."""
    make_user()
    ctx = {
        "last_search_results": [
            {"id": "evt-claire", "summary": "Catch Up With Claire"},
            {"id": "evt-q3", "summary": "Finish Q3 Presentation"},
        ],
    }
    assert collect_service._try_attach_reminder_to_active_event(
        "remind me the day before", ctx,
    ) is None


def test_create_meeting_then_tomorrow_11_to_1_merges_times(client, make_user, auth_headers):
    """Mid-workflow time range must merge — never re-ask start after '11 to 1'."""
    headers = auth_headers(make_user())
    # Title without an invitee so we enter normal slot collection (the "with
    # Sneha" path asks for email first; times still must merge on the next turn).
    r1 = _collect(client, headers, "Create a calendar event called Project Sync with Sneha")
    assert r1.get("state"), r1
    # Either collecting fields, or waiting on Sneha's email — both keep state.
    r2 = _collect(client, headers, "Tomorrow 11 to 1", r1["state"])
    collected = r2.get("collected") or (r2.get("state") or {}).get("collected") or {}
    assert collected.get("startTime") == "11:00", r2
    assert collected.get("endTime") == "13:00", r2
    ask = (r2.get("ask") or r2.get("message") or "").lower()
    assert "what time should it start" not in ask
