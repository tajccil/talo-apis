"""Natural-language scheduling: casual intent, dynamic titles, recurrence.

Pins the behaviour described in the "conversation style + intelligent recurrence"
work against the exact example phrases from the brief, at the deterministic layer
(no LLM/app needed) so it stays reproducible:
- Goal 2: everyday intentions ("I want to go to the gym every Thursday") are
  recognised as scheduling, while other-service asks ("the weather") are not;
- Goal 3: the title is derived from the activity, in Title Case;
- Goal 4: recurrence is extracted from natural schedules;
- Goal 6: an update compiles a recurrence *change* (frequency optional).
"""
from datetime import datetime

from app.automation import calendar_flow, intent_schemas, slot_filler
from app.automation import event_resolution as er

NOW = datetime(2026, 7, 16, 10, 0)  # a Thursday


# --- Goal 2: casual scheduling intent --------------------------------------

def test_everyday_intentions_are_recognised_as_scheduling():
    for message in (
        "I'm planning to go swimming tomorrow.",
        "I want to go to the gym every Thursday.",
        "I'm thinking of playing football every Friday evening.",
        "I'd like to visit my parents every second Sunday.",
        "I want to go shopping once a month.",
        "Every weekday I want to study.",
        "I want to walk every morning.",
    ):
        assert calendar_flow.classify_calendar_intent(message) == "calendar_create_event", message


def test_other_service_asks_are_not_mistaken_for_events():
    for message in (
        "I want to know the weather tomorrow.",
        "I'd like to see my emails.",
        "I want to check my tasks for today.",
        "I want to learn Spanish.",  # no time/recurrence -> not scheduled
    ):
        assert calendar_flow.classify_calendar_intent(message) != "calendar_create_event", message


# --- Goal 3: dynamic titles -------------------------------------------------

def test_titles_are_derived_from_the_activity_in_title_case():
    cases = {
        "I want to go swimming.": "Swimming",
        "I'm planning to visit London.": "Visit London",
        "I need to revise maths.": "Revise Maths",
        "I'd like to play cricket.": "Play Cricket",
        "I want to work on my startup.": "Work on Startup",
        "go to the gym": "Gym",
    }
    for message, title in cases.items():
        assert slot_filler.derive_activity_title(message) == title, message


def test_plain_boilerplate_yields_no_derived_title():
    # "add a calendar event" names no activity -> ask, don't invent a title.
    assert slot_filler.derive_activity_title("I need to add a calendar event.") is None
    assert slot_filler.derive_activity_title("book a meeting") is None


# --- Goal 4: recurrence extraction -----------------------------------------

def test_recurrence_is_extracted_from_natural_schedules():
    assert slot_filler.extract_recurrence("every Thursday") == {
        "recurrenceFreq": "weekly", "recurrenceDaysOfWeek": ["thursday"]}
    assert slot_filler.extract_recurrence("every second Sunday") == {
        "recurrenceFreq": "weekly", "recurrenceInterval": 2, "recurrenceDaysOfWeek": ["sunday"]}
    assert slot_filler.extract_recurrence("once a month") == {"recurrenceFreq": "monthly"}
    assert slot_filler.extract_recurrence("every fortnight") == {
        "recurrenceFreq": "weekly", "recurrenceInterval": 2}
    assert slot_filler.extract_recurrence("every weekday") == {
        "recurrenceFreq": "weekly",
        "recurrenceDaysOfWeek": ["monday", "tuesday", "wednesday", "thursday", "friday"]}
    assert slot_filler.extract_recurrence("only on weekends") == {
        "recurrenceFreq": "weekly", "recurrenceDaysOfWeek": ["saturday", "sunday"]}
    assert slot_filler.extract_recurrence("every morning") == {"recurrenceFreq": "daily"}
    assert slot_filler.extract_recurrence("every first Monday") == {
        "recurrenceFreq": "monthly", "recurrenceDaysOfWeek": ["monday"], "recurrenceSetpos": 1}
    # A one-off phrase implies no repetition.
    assert slot_filler.extract_recurrence("tomorrow at 4 pm") == {}


def test_full_extract_gives_title_date_and_recurrence_together():
    out = slot_filler.extract_calendar("I want to go to the gym every Thursday", {}, [], NOW)
    assert out["title"] == "Gym"
    assert out["recurrenceFreq"] == "weekly"
    assert out["recurrenceDaysOfWeek"] == ["thursday"]

    # "every morning" implies a daily event at a sensible default time.
    walk = slot_filler.extract_calendar("I want to walk every morning", {}, [], NOW)
    assert walk["title"] == "Walk" and walk["recurrenceFreq"] == "daily"
    assert walk["startTime"] == "08:00"


# --- Goal 6: an update compiles a recurrence CHANGE ------------------------

def _update_schema():
    return intent_schemas.for_intent("update_calendar_event")


def test_explicit_recurrence_change_compiles_a_full_rule():
    schema = _update_schema()
    payload = schema.compile(
        {"title": "Gym", "recurrenceFreq": "weekly", "recurrenceDaysOfWeek": ["tuesday"]},
        NOW, "Europe/London",
    )
    assert payload["recurrence"] == {"freq": "weekly", "days_of_week": ["tuesday"]}


def test_day_only_change_compiles_a_partial_rule_for_the_connector_to_merge():
    schema = _update_schema()
    payload = schema.compile({"title": "Gym", "recurrenceDaysOfWeek": ["tuesday"]}, NOW, None)
    # No frequency — the connector merges this onto the existing rule.
    assert payload["recurrence"] == {"days_of_week": ["tuesday"]}


def test_a_plain_time_edit_does_not_touch_recurrence():
    schema = _update_schema()
    payload = schema.compile({"title": "Gym", "startDate": "2026-07-21", "startTime": "19:00"}, NOW, None)
    assert "recurrence" not in payload


# --- Goal 7: "change it to every Tuesday" refers to the remembered event ----

def test_recurrence_change_resolves_to_the_recently_created_event():
    ctx = {}
    er.remember_event(ctx, "last_created_event", {"id": "gym", "summary": "Gym"})
    out = er.resolve_event(
        None, action="update", collected={"title": "it"}, now=NOW,
        calendar_context=ctx, message="change it to every Tuesday",
        search_events=lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not search")),
    )
    assert out["status"] == er.RESOLVED and out["event"]["event_id"] == "gym"


# --- end-to-end through /api/automation/collect (deterministic, LLM off) ----

def _collect(client, headers, message, state=None):
    return client.post(
        "/api/automation/collect",
        json={"message": message, "state": state}, headers=headers,
    ).get_json()


def test_casual_gym_request_creates_recurring_event_and_only_asks_the_time(client, make_user, auth_headers):
    headers = auth_headers(make_user())

    r1 = _collect(client, headers, "I want to go to the gym every Thursday")
    assert r1["matched"] is True
    assert r1["intent"] == "create_calendar_event"
    assert r1["collected"]["title"] == "Gym"
    assert r1["collected"]["recurrenceFreq"] == "weekly"
    assert r1["collected"]["recurrenceDaysOfWeek"] == ["thursday"]
    # A time is genuinely needed — but the title/day were never asked for.
    assert r1["complete"] is False
    assert "title" not in r1["missing_fields"]

    r2 = _collect(client, headers, "7 am to 8 am", r1["state"])
    assert r2["complete"] is True
    assert r2["payload"]["title"] == "Gym"
    assert r2["payload"]["recurrence"]["freq"] == "weekly"
    assert r2["payload"]["recurrence"]["days_of_week"] == ["thursday"]


def test_change_it_to_every_tuesday_updates_the_remembered_event(client, make_user, auth_headers):
    headers = auth_headers(make_user())

    # Prime the conversation memory with a just-created recurring event, exactly
    # as enrich_execute_response would after the create above executed.
    state = calendar_flow.state_with_calendar_context(
        None, {}, [], {"last_created_event": {"id": "gym", "summary": "Gym", "calendar_id": "primary"}},
    )
    r = _collect(client, headers, "change it to every Tuesday", state)
    assert r["intent"] == "update_calendar_event"
    assert r["complete"] is True
    assert r["payload"]["event_id"] == "gym"
    assert r["payload"]["recurrence"] == {"freq": "weekly", "days_of_week": ["tuesday"]}
