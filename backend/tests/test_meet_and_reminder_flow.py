"""Meet booking (title/time/invitees) and reminder collection.

A Meet must gather a title, a start, an end, and at least one invitee, then offer
an optional round for extra people. A reminder only needs to know what it is
about and when. Both finish with a plain-English sentence, never a payload.
"""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.automation import action_summary, calendar_flow, intent_schemas, slot_filler


def _collect(client, headers, message, state=None):
    return client.post("/api/automation/collect",
                       json={"message": message, "state": state}, headers=headers).get_json()


def _app_today(client):
    """Today in the app's configured timezone — 'tomorrow' resolves in that zone,
    so a naive date.today() (UTC) is a day off across the UTC/zone date boundary."""
    tz = client.application.config.get("DEFAULT_TIMEZONE") or "UTC"
    return datetime.now(ZoneInfo(tz)).date()


# --- routing ---------------------------------------------------------------

def test_book_a_meet_is_a_meet_not_a_plain_event():
    # "meet" the noun asks for a Meet; "meeting" on its own is a calendar event
    # (which needs no attendees), so \b must keep the two apart.
    assert calendar_flow.is_meet_request("i need to book a meet") is True
    assert calendar_flow.is_meet_request("set up a google meet") is True
    assert calendar_flow.is_meet_request("schedule a meeting with bob@example.com") is True
    assert calendar_flow.is_meet_request("schedule a meeting") is False
    assert calendar_flow.classify_calendar_intent("i need to book a meet") == "meet_create_meeting"
    assert calendar_flow.classify_calendar_intent("schedule a meeting") == "calendar_create_event"


def test_reminder_routes_to_its_own_intent():
    assert calendar_flow.classify_calendar_intent("set a reminder") == "create_reminder"
    assert calendar_flow.classify_calendar_intent("remind me to call mom") == "create_reminder"
    # Cancelling still cancels; the reminder rule must not steal it.
    assert calendar_flow.classify_calendar_intent("cancel my reminder") == "calendar_cancel_event"


def test_reminder_shares_the_calendar_tool_without_shadowing_it():
    # Two intents, one tool: the tool must still resolve to the plain event.
    assert intent_schemas.for_tool("calendar_create_event").intent == "create_calendar_event"
    assert intent_schemas.resolve("create_reminder").intent == "create_reminder"
    assert intent_schemas.resolve("create_reminder").tool == "calendar_create_event"


# --- the Meet conversation -------------------------------------------------

def _book_a_meet_up_to_first_invitee(client, headers):
    """Walk the conversation to the point where one invitee has been given."""
    tomorrow = (_app_today(client) + timedelta(days=1)).isoformat()

    r1 = _collect(client, headers, "i need to book a meet")
    assert r1["intent"] == "create_meeting"
    assert r1["complete"] is False
    assert "title" in r1["missing_fields"]

    r2 = _collect(client, headers, "project sync", r1["state"])
    assert r2["collected"]["title"] == "Project sync"

    r3 = _collect(client, headers, "tomorrow at 4 pm", r2["state"])
    assert r3["collected"]["startDate"] == tomorrow
    assert r3["questions"][0]["field"] == "end"

    r4 = _collect(client, headers, "5 pm", r3["state"])
    # Everything but the people is known -> it must now insist on an invitee.
    assert r4["complete"] is False
    assert r4["missing_fields"] == ["attendees"]

    r5 = _collect(client, headers, "alice@example.com", r4["state"])
    assert r5["collected"]["attendees"] == ["alice@example.com"]
    # One invitee is enough to run, but the optional extra-people round comes first.
    assert r5["complete"] is False
    assert r5["missing_fields"] == ["attendees_more"]
    return r5


def test_booking_a_meet_asks_title_time_then_at_least_one_invitee(client, make_user, auth_headers):
    _book_a_meet_up_to_first_invitee(client, auth_headers(make_user()))


def test_extra_invitees_are_optional_and_a_refusal_completes(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    r5 = _book_a_meet_up_to_first_invitee(client, headers)

    r6 = _collect(client, headers, "bob@example.com", r5["state"])
    assert r6["collected"]["attendees"] == ["alice@example.com", "bob@example.com"]
    assert r6["complete"] is False  # asks again — the user may have more

    r7 = _collect(client, headers, "no", r6["state"])
    assert r7["complete"] is True
    assert r7["tool"] == "meet_create_meeting"
    assert r7["payload"]["attendees"] == ["alice@example.com", "bob@example.com"]
    assert "attendees_done" not in r7["payload"]  # bookkeeping never reaches the API


def test_declining_extra_invitees_immediately_completes(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    r = _collect(client, headers, "book a meet called standup tomorrow 9 am to 10 am")
    assert r["intent"] == "create_meeting"
    assert r["missing_fields"] == ["attendees"]
    r = _collect(client, headers, "alice@example.com", r["state"])
    r = _collect(client, headers, "that's everyone", r["state"])
    assert r["complete"] is True
    assert r["payload"]["attendees"] == ["alice@example.com"]


def test_a_last_invitee_and_a_decline_in_one_message_completes(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    r = _book_a_meet_up_to_first_invitee(client, headers)
    r = _collect(client, headers, "bob@example.com and that's all", r["state"])
    assert r["complete"] is True
    assert r["payload"]["attendees"] == ["alice@example.com", "bob@example.com"]


def test_an_unclear_reply_re_asks_rather_than_booking(client, make_user, auth_headers):
    # Completing here would create the event and email every invitee, so anything
    # that is neither an address nor a decline must ask again.
    headers = auth_headers(make_user())
    r = _book_a_meet_up_to_first_invitee(client, headers)
    r = _collect(client, headers, "hmm hold on", r["state"])
    assert r["complete"] is False
    assert r["missing_fields"] == ["attendees_more"]


def test_is_decline_recognises_refusals_but_not_addresses():
    for yes in ("no", "Nope.", "nah", "none", "no one else", "nobody else", "that's all",
                "thats it", "just me", "no thanks", "skip it", "nothing else",
                # The address is collected separately, so what remains is the decline.
                "bob@example.com and that's all", "no, add bob@example.com"):
        assert slot_filler.is_decline(yes) is True, yes
    for no in ("alice@example.com", "add bob@example.com", "hold on", "not sure yet",
               "my manager", ""):
        assert slot_filler.is_decline(no) is False, no


def test_a_meet_never_asks_about_people_before_the_time_is_known(client, make_user, auth_headers):
    # The optional round must not interleave with a still-missing end time.
    headers = auth_headers(make_user())
    r = _collect(client, headers, "book a meet with alice@example.com called standup tomorrow at 9 am")
    assert r["collected"]["attendees"] == ["alice@example.com"]
    assert r["complete"] is False
    assert r["missing_fields"] == ["end"]  # not "attendees_more"


def test_plain_meeting_still_needs_no_attendees(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    r = _collect(client, headers, "schedule a meeting called standup tomorrow 9 am to 10 am")
    assert r["intent"] == "create_calendar_event"
    assert r["complete"] is True


# --- the reminder conversation ---------------------------------------------

def test_reminder_asks_what_and_when(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    tomorrow = (_app_today(client) + timedelta(days=1)).isoformat()

    r1 = _collect(client, headers, "set a reminder")
    assert r1["intent"] == "create_reminder"
    assert r1["tool"] == "calendar_create_event"
    assert r1["complete"] is False
    assert [q["question"] for q in r1["questions"]] == [
        "What should I remind you about?", "When should I remind you?",
    ]

    r2 = _collect(client, headers, "call mom", r1["state"])
    assert r2["collected"]["title"] == "Call mom"
    assert r2["questions"][0]["field"] == "start"

    r3 = _collect(client, headers, "tomorrow at 4 pm", r2["state"])
    assert r3["complete"] is True
    assert r3["mode"] == "write"
    assert r3["payload"]["start"] == f"{tomorrow}T16:00:00"
    # Notify at the moment it is due, not the calendar's "10 minutes before".
    assert r3["payload"]["reminder_minutes"] == 0


def test_reminder_in_one_message_completes(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    tomorrow = (_app_today(client) + timedelta(days=1)).isoformat()
    r = _collect(client, headers, "remind me to call mom tomorrow at 4 pm")
    assert r["intent"] == "create_reminder"
    assert r["complete"] is True
    assert r["payload"]["title"] == "Call mom"
    assert r["payload"]["start"] == f"{tomorrow}T16:00:00"
    assert r["payload"]["end"] == f"{tomorrow}T16:15:00"


def test_reminder_title_keeps_a_leading_verb():
    now = datetime(2026, 7, 9, 9, 0)
    # The shared title cleaner strips a leading "call"; a reminder must not.
    assert slot_filler.extract_reminder("set a reminder to call mom tomorrow at 4pm", {}, [], now) == {
        "title": "Call mom", "startDate": "2026-07-10", "startTime": "16:00",
    }
    assert slot_filler.extract_reminder("remind me about the standup at 9am", {}, [], now)["title"] == "Standup"
    # A reminder has no invitees, even when the message contains an address.
    assert "attendees" not in slot_filler.extract_reminder("remind me to email bob@x.com at 9am", {}, [], now)


def test_reminder_event_carries_a_popup_at_the_start():
    from app.integrations.google.calendar_connector import CalendarConnector

    body = CalendarConnector._build_event_body(
        None, {"title": "Call mom", "start": "2026-07-10T16:00:00", "reminder_minutes": 0},
    )
    assert body["reminders"] == {"useDefault": False, "overrides": [{"method": "popup", "minutes": 0}]}


# --- what the user is told afterwards --------------------------------------

def test_summary_names_the_thing_the_time_and_the_people():
    text = action_summary.describe(
        "create_meeting",
        {"title": "Project sync", "start": "2026-07-10T16:00:00", "end": "2026-07-10T17:00:00",
         "attendees": ["alice@example.com", "bob@example.com"]},
        {"meeting_url": "https://meet.google.com/abc-defg-hij"},
    )
    assert text == (
        "Brilliant! I've set up your Google Meet “Project sync” on Friday, 10 July "
        "from 4:00 pm to 5:00 pm and sent an invite to alice@example.com and bob@example.com. "
        "Everyone invited has the link: https://meet.google.com/abc-defg-hij"
    )


def test_summary_for_event_and_reminder():
    assert action_summary.describe(
        "create_calendar_event",
        {"title": "Standup", "start": "2026-07-10T09:00:00", "end": "2026-07-10T09:30:00"},
    ) == "Brilliant! I've added “Standup” to your calendar on Friday, 10 July from 9:00 am to 9:30 am."
    # A reminder is a moment: its 15-minute tail is an implementation detail.
    assert action_summary.describe(
        "create_reminder",
        {"title": "Call mom", "start": "2026-07-10T16:00:00", "end": "2026-07-10T16:15:00"},
    ) == "Done! I'll remind you about “Call mom” on Friday, 10 July at 4:00 pm."


def test_summary_spans_midnight_and_tolerates_missing_pieces():
    assert action_summary.describe(
        "create_calendar_event",
        {"title": "Hackathon", "start": "2026-07-10T22:00:00", "end": "2026-07-11T02:00:00"},
    ) == ("Brilliant! I've added “Hackathon” to your calendar from Friday, 10 July at 10:00 pm "
          "to Saturday, 11 July at 2:00 am.")
    assert action_summary.describe("create_task", {}) == "Added (untitled) to your tasks."
    assert action_summary.describe("create_calendar_event", {"title": "X", "start": "nonsense"}) == (
        "Brilliant! I've added “X” to your calendar."
    )
    assert action_summary.describe("list_events", {}) is None  # unknown -> caller decides


def test_summary_reflects_recurrence():
    # Goal 10: the confirmation says how often it repeats.
    assert action_summary.describe(
        "create_calendar_event",
        {"title": "Gym", "start": "2026-07-16T07:00:00", "end": "2026-07-16T08:00:00",
         "recurrence": {"freq": "weekly", "interval": 1, "days_of_week": ["thursday"],
                        "end": {"type": "never"}}},
    ) == ("Brilliant! I've added “Gym” to your calendar on Thursday, 16 July "
          "from 7:00 am to 8:00 am repeating every Thursday.")
    # A recurrence-only update reads as "now repeats …".
    assert action_summary.describe(
        "update_calendar_event",
        {"title": "Gym", "recurrence": {"freq": "weekly", "interval": 1,
                                        "days_of_week": ["tuesday"], "end": {"type": "never"}}},
    ) == "All sorted! “Gym” now repeats every Tuesday."
    # "make it Tuesday" sends a PARTIAL rule (no freq) in the payload; the summary
    # must still say the day. It prefers the merged rule the connector returns.
    assert action_summary.describe(
        "update_calendar_event",
        {"title": "Gym", "recurrence": {"days_of_week": ["tuesday"]}},
    ) == "All sorted! “Gym” now repeats every Tuesday."
    assert action_summary.describe(
        "update_calendar_event",
        {"title": "Gym", "recurrence": {"days_of_week": ["tuesday"]}},
        {"recurrence": {"freq": "weekly", "interval": 2, "days_of_week": ["tuesday"],
                        "end": {"type": "never"}}},
    ) == "All sorted! “Gym” now repeats every other Tuesday."


def test_approve_returns_the_summary(client, make_user, auth_headers, connect_account, monkeypatch):
    from app.integrations.google.calendar_connector import CalendarConnector

    user = make_user()
    connect_account(user, ["https://www.googleapis.com/auth/calendar.events"])
    headers = auth_headers(user)

    class Svc:
        def events(self):
            return self

        def insert(self, **kwargs):
            class R:
                def execute(self_inner):
                    return {"id": "evt1", "htmlLink": "https://cal/evt1"}

            return R()

    monkeypatch.setattr(CalendarConnector, "_service", lambda self: Svc())

    resp = client.post("/api/automation/approve", headers=headers, json={
        "tool": "calendar_create_event",
        "intent": "create_reminder",
        "params": {"title": "Call mom", "start": "2026-07-10T16:00:00",
                   "end": "2026-07-10T16:15:00", "reminder_minutes": 0},
    })
    assert resp.status_code == 200
    # The intent decides the wording — the same tool backs a plain event.
    assert resp.get_json()["summary"] == "Done! I'll remind you about “Call mom” on Friday, 10 July at 4:00 pm."
