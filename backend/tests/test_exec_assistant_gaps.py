"""Executive-assistant gap fixes (spec remediation).

Covers the five behaviours added to close real gaps against the AI-Executive-
Assistant spec:

1. Semantic confirmation coverage + no re-prompt loop ("I will manage").
2. Compact time-range parsing ("7-8am", "9-10pm").
3. Full-day free-time answer ("when am I free tomorrow?").
4. Recurring-delete scope (this / following / series).
5. Person memory ("invite him too").

The recurring-delete *decision* is tested as a pure function (``_plan_cancel``)
across all three scopes and the tricky edges; the live Google ``UNTIL``
truncation itself is not exercised here (it needs the real API).
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from zoneinfo import ZoneInfo

from app.automation import (
    calendar_flow,
    collect_service,
    conflict_check,
    free_time,
    slot_filler,
)
from app.integrations.core import scope_registry
from app.integrations.google import calendar_connector as cc


def _spy_execute(monkeypatch):
    """Capture the params a connected write is executed with (the backend now
    owns execution), so a test can assert on the compiled payload the same way it
    used to read ``turn["payload"]``. Returns the captured dict."""
    captured: dict = {}

    def fake_run(u, tool, params, confirmed=False):
        captured["tool"] = tool
        captured["params"] = params
        return {"mode": "write", "tool": tool, "executed": True, "result": dict(params)}

    monkeypatch.setattr(collect_service.execution_policy, "run", fake_run)
    return captured
from app.models.conversation import Conversation

TZ = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 7, 15, 10, 0, tzinfo=TZ)


# --- 1. semantic confirmation ------------------------------------------------

_YES = ["yes", "okay", "sure", "go ahead", "sounds good", "add it", "do it",
        "fine", "that's okay", "I will manage", "keep both", "ignore conflict",
        "continue", "proceed", "no problem", "override it"]
_NO = ["cancel", "don't", "stop", "leave it", "no", "not now", "nope"]


@pytest.mark.parametrize("phrase", _YES)
def test_confirmation_yes_phrases_proceed(phrase):
    assert conflict_check.interpret_reply(phrase, {"kind": "overlap"})["action"] == "proceed"


@pytest.mark.parametrize("phrase", _NO)
def test_confirmation_no_phrases_cancel(phrase):
    assert conflict_check.interpret_reply(phrase, {"kind": "overlap"})["action"] == "cancel"


def test_confirmation_refinement_stays_unclear():
    # A new time is a refinement, not an answer to the yes/no prompt.
    assert conflict_check.interpret_reply("make it 6pm instead", {"kind": "overlap"})["action"] == "unclear"


# --- 2. compact time ranges --------------------------------------------------

def test_compact_ranges_keep_both_ends():
    assert slot_filler.find_times("7-8am") == ["07:00", "08:00"]
    assert slot_filler.find_times("9-10pm") == ["21:00", "22:00"]
    assert slot_filler.find_times("7:30-8:30am") == ["07:30", "08:30"]
    # Already-suffixed ranges keep working; cross-meridian flips the start.
    assert slot_filler.find_times("6am-7am") == ["06:00", "07:00"]
    assert slot_filler.find_times("11-1pm") == ["11:00", "13:00"]
    # A bare "3-4" with no am/pm is NOT a time (could be anything) — unchanged.
    assert slot_filler.find_times("call 3-4") == []


def test_recurring_activity_with_compact_range():
    gym = slot_filler.extract_calendar(
        "gym every monday wednesday friday 7-8am", {}, [], NOW)
    assert gym["startTime"] == "07:00" and gym["endTime"] == "08:00"
    assert gym["recurrenceFreq"] == "weekly"
    assert gym["recurrenceDaysOfWeek"] == ["monday", "wednesday", "friday"]

    study = slot_filler.extract_calendar("study every day 9-10pm", {}, [], NOW)
    assert study["startTime"] == "21:00" and study["endTime"] == "22:00"
    assert study["recurrenceFreq"] == "daily"


# --- 3. full-day free time ---------------------------------------------------

def test_phrase_availability_lists_gaps_and_handles_full_day():
    gaps = [
        (datetime(2026, 7, 16, 8, 0), datetime(2026, 7, 16, 15, 0)),
        (datetime(2026, 7, 16, 17, 0), datetime(2026, 7, 16, 23, 0)),
    ]
    msg = free_time.phrase_availability(gaps)
    assert "8 AM" in msg and "3 PM" in msg and "5 PM" in msg
    assert free_time.phrase_availability([]).lower().startswith("you're fully booked")


def test_when_am_i_free_only_carries_a_date_not_a_time():
    out = slot_filler.extract_calendar_free("when am I free tomorrow", {}, NOW)
    assert out.get("startDate") and not out.get("startTime")
    # An explicit window is still captured (windowed path preserved).
    windowed = slot_filler.extract_calendar_free("free between 2pm and 6pm tomorrow", {}, NOW)
    assert windowed.get("startTime") == "14:00" and windowed.get("endTime") == "18:00"


# --- 4. recurring-delete scope (pure decision) -------------------------------

_MASTER_REC = ["RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR"]
_INST = datetime(2026, 7, 20, 9, 0, tzinfo=timezone.utc)
_MASTER_START = datetime(2026, 7, 1, 9, 0, tzinfo=timezone.utc)


def _plan(scope, **kw):
    base = dict(event_id="inst1", recurring_event_id="mast",
                instance_start=_INST, master_recurrence=_MASTER_REC,
                master_start=_MASTER_START)
    base.update(kw)
    return cc._plan_cancel(scope, **base)


def test_plan_cancel_series_deletes_master():
    assert _plan("series") == {"op": "delete", "event_id": "mast"}


def test_plan_cancel_instance_deletes_that_occurrence():
    assert _plan("instance") == {"op": "delete", "event_id": "inst1"}


def test_plan_cancel_following_truncates_master_with_utc_until():
    plan = _plan("following")
    assert plan["op"] == "truncate" and plan["master_id"] == "mast"
    # UNTIL is UTC (Z), second-precision, one second before the instance start,
    # so the chosen occurrence itself is excluded.
    assert plan["recurrence"] == ["RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR;UNTIL=20260720T085959Z"]


def test_plan_cancel_following_at_first_instance_deletes_whole_series():
    # UNTIL before the series start would be an empty rule -> delete the master.
    assert _plan("following", instance_start=_MASTER_START) == {"op": "delete", "event_id": "mast"}


def test_plan_cancel_following_on_non_instance_deletes_self():
    assert _plan("following", recurring_event_id=None) == {"op": "delete", "event_id": "inst1"}


@pytest.mark.parametrize("reply,expected", [
    ("just this one", "instance"),
    ("this and following", "following"),
    ("the entire series", "series"),
    ("1", "instance"), ("2", "following"), ("3", "series"),
    ("never mind", "cancel"), ("from now on", "following"),
    ("delete all of them", "series"), ("huh?", "unclear"),
])
def test_interpret_delete_scope(reply, expected):
    assert collect_service._interpret_delete_scope(reply) == expected


# --- 5. person memory (helpers) ---------------------------------------------

def test_person_memory_recalls_by_pronoun():
    ctx: dict = {}
    collect_service._remember_person(ctx, "Taj", "taj@example.com")
    assert collect_service._recalled_person_email(ctx, "invite him too") == "taj@example.com"
    assert collect_service._recalled_person_email(ctx, "add her") == "taj@example.com"
    # No pronoun -> no recall (a fresh name must go through normal resolution).
    assert collect_service._recalled_person_email(ctx, "invite Nidhi") is None
    # Nothing remembered -> nothing recalled.
    assert collect_service._recalled_person_email({}, "invite him") is None


def test_collect_invite_him_resolves_remembered_person(app, make_user, connect_account, monkeypatch):
    """End-to-end: a pronoun invite pulls the remembered person from the carried
    context, with no fresh contact search."""
    user = make_user()
    _connect_calendar(user, connect_account)
    monkeypatch.setattr(calendar_flow, "list_events_between", lambda *a, **k: [])
    monkeypatch.setattr(
        "app.automation.attendee_resolution.resolve_hint",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must resolve 'him' from memory, not search")),
    )
    state = {
        "intent": "create_meeting",
        "collected": {},
        "asked": [],
        "calendar_context": {"last_person": {"name": "Taj", "email": "taj@example.com"}},
    }
    turn = collect_service.collect(
        user, app.config,
        "set up a sync tomorrow at 3pm for 30 minutes and invite him", state, now=NOW)
    collected = (turn.get("payload") or {}).get("attendees") or \
        (turn.get("state", {}).get("collected", {}) or {}).get("attendees") or []
    assert "taj@example.com" in collected


# --- G1: pending-action persistence + resume --------------------------------

def test_pending_action_roundtrip_and_ttl(app, make_user):
    from datetime import timedelta
    from app.models.types import utcnow
    user = make_user()
    conv = Conversation(user_id=str(user.id)).save()
    cid = str(conv.id)

    assert collect_service._recall_pending_action(cid) is None
    # No-progress collection is not stashed.
    collect_service._remember_pending_action(cid, "create_calendar_event", {"attendees_done": True}, [])
    assert collect_service._recall_pending_action(cid) is None
    # Real progress is stashed and recalled.
    collect_service._remember_pending_action(
        cid, "create_calendar_event", {"title": "Dinner", "startDate": "2026-07-20"}, ["startTime"])
    pa = collect_service._recall_pending_action(cid)
    assert pa and pa["intent"] == "create_calendar_event" and pa["collected"]["title"] == "Dinner"
    # Clear-by-intent only clears a match.
    collect_service._clear_pending_action(cid, only_intent="something_else")
    assert collect_service._recall_pending_action(cid) is not None
    collect_service._clear_pending_action(cid, only_intent="create_calendar_event")
    assert collect_service._recall_pending_action(cid) is None
    # Stale entries (older than the TTL) are ignored.
    conv.reload()
    conv.pending_action = {"intent": "create_calendar_event", "collected": {"title": "Old"},
                           "asked": [], "updated_at": utcnow() - timedelta(hours=48)}
    conv.save()
    assert collect_service._recall_pending_action(cid) is None
    # No conversation -> no-op, no raise.
    collect_service._remember_pending_action(None, "x", {"title": "y"}, [])
    assert collect_service._recall_pending_action(None) is None


def test_topic_switch_stashes_pending_then_resume_continues(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar") + scope_registry.scopes_for("gmail"))
    monkeypatch.setitem(app.config, "KNOWLEDGE_SYNC_ENABLED", False)
    conv = Conversation(user_id=str(user.id)).save()
    cid = str(conv.id)
    monkeypatch.setattr(calendar_flow, "list_events_between", lambda *a, **k: [])

    # 1) Start a create that's missing the time.
    t1 = collect_service.collect(user, app.config, "create a dinner event tomorrow", {}, now=NOW, conversation_id=cid)
    assert t1["complete"] is False
    create_intent = t1["intent"]

    # 2) Switch topic to email mid-collection. The email request is handled (NOT
    #    the dinner time re-asked), and the dinner is stashed server-side.
    t2 = collect_service.collect(user, app.config, "check my emails today", t1["state"], now=NOW, conversation_id=cid)
    assert t2.get("tool") == "gmail_search_messages" or t2.get("reply", "").startswith("email")
    conv.reload()
    assert conv.pending_action and conv.pending_action["intent"] == create_intent
    assert "dinner" in (conv.pending_action["collected"].get("title") or "").lower()

    # 3) Resume — picks up the dinner (title preserved), does not restart.
    t3 = collect_service.collect(user, app.config, "continue the dinner event", {}, now=NOW, conversation_id=cid)
    assert t3["intent"] == create_intent
    assert "dinner" in ((t3.get("state", {}).get("collected", {}) or {}).get("title") or "").lower()
    # Resume consumed the stash.
    conv.reload()
    assert not conv.pending_action


def test_calendar_interruption_also_stashes_and_resumes(app, make_user, connect_account, monkeypatch):
    """A CALENDAR interruption mid-create ('what do I have tomorrow?') must also
    stash the pending action, not just a cross-connector switch."""
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    monkeypatch.setitem(app.config, "KNOWLEDGE_SYNC_ENABLED", False)
    conv = Conversation(user_id=str(user.id)).save()
    cid = str(conv.id)
    monkeypatch.setattr(calendar_flow, "list_events_between", lambda *a, **k: [])

    t1 = collect_service.collect(user, app.config, "create a dinner event tomorrow", {}, now=NOW, conversation_id=cid)
    assert t1["complete"] is False
    create_intent = t1["intent"]

    # Glance at the calendar mid-create — a same-connector switch.
    collect_service.collect(user, app.config, "what do I have tomorrow?", t1["state"], now=NOW, conversation_id=cid)
    conv.reload()
    assert conv.pending_action and conv.pending_action["intent"] == create_intent

    t3 = collect_service.collect(user, app.config, "continue the dinner event", {}, now=NOW, conversation_id=cid)
    assert t3["intent"] == create_intent
    assert "dinner" in ((t3.get("state", {}).get("collected", {}) or {}).get("title") or "").lower()


def test_resume_does_not_clobber_a_live_incomplete_action(app, make_user, connect_account, monkeypatch):
    """A stale stash of a DIFFERENT intent must not hijack a live in-progress
    action when the message merely contains 'continue'/'finish'."""
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    conv = Conversation(user_id=str(user.id)).save()
    cid = str(conv.id)
    monkeypatch.setattr(calendar_flow, "list_events_between", lambda *a, **k: [])
    # A stale stashed dinner (create_calendar_event).
    collect_service._remember_pending_action(
        cid, "create_calendar_event", {"title": "Dinner", "startDate": "2026-07-20"}, ["startTime"])
    # A live, incomplete meeting collection carried in state; "finish" must NOT
    # swap it for the stale dinner.
    live_state = {"intent": "create_meeting", "collected": {"title": "Sync", "startDate": "2026-07-16"},
                  "asked": [], "calendar_context": {}}
    out = collect_service.collect(user, app.config, "let's finish setting the time", live_state, now=NOW, conversation_id=cid)
    assert out.get("intent") == "create_meeting"  # stayed on the live action
    conv.reload()
    assert conv.pending_action  # stale dinner untouched


def test_pending_cleared_when_action_completes(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    conv = Conversation(user_id=str(user.id)).save()
    cid = str(conv.id)
    monkeypatch.setattr(calendar_flow, "list_events_between", lambda *a, **k: [])
    # Seed a stashed dinner, then complete a same-intent create in this convo.
    collect_service._remember_pending_action(
        cid, "create_calendar_event", {"title": "Dinner", "startDate": "2026-07-20"}, ["startTime"])
    done = collect_service.collect(
        user, app.config, "create a lunch event tomorrow from 1pm to 2pm", {}, now=NOW, conversation_id=cid)
    assert done["complete"] is True and done["intent"] == "create_calendar_event"
    conv.reload()
    assert not conv.pending_action


# --- collect-level: delete-scope prompt across resolution paths --------------

def _connect_calendar(user, connect_account):
    connect_account(user, scope_registry.scopes_for("calendar"))


def _recurring(monkeypatch):
    monkeypatch.setattr(calendar_flow, "recurrence_info",
                        lambda *a, **k: {"is_recurring": True, "recurring_event_id": "mast"})


def test_collect_recurring_delete_prompts_scope_single_match(app, make_user, connect_account, monkeypatch):
    user = make_user()
    _connect_calendar(user, connect_account)
    monkeypatch.setattr(calendar_flow, "search_events_for_resolution",
                        lambda *a, **k: [{"id": "s1", "summary": "Swimming",
                                          "start": {"dateTime": "2026-07-20T09:00:00+05:30"},
                                          "end": {"dateTime": "2026-07-20T10:00:00+05:30"}}])
    _recurring(monkeypatch)
    captured = _spy_execute(monkeypatch)

    turn1 = collect_service.collect(user, app.config, "delete swimming", None, now=NOW)
    assert turn1["reply"] == "delete_scope"
    assert {o["id"] for o in turn1["delete_scope_options"]} == {"instance", "following", "series"}

    turn2 = collect_service.collect(user, app.config, "the entire series", turn1["state"], now=NOW)
    assert turn2["complete"] is True and turn2["executed"] is True
    assert captured["params"]["delete_scope"] == "series"
    assert captured["params"]["event_id"] == "s1"


def test_collect_recurring_delete_prompt_on_card_tap(app, make_user, connect_account, monkeypatch):
    """The dominant path: a tapped selection card sends back only event_id."""
    user = make_user()
    _connect_calendar(user, connect_account)
    _recurring(monkeypatch)
    captured = _spy_execute(monkeypatch)

    state = {"intent": "cancel_calendar_event", "collected": {"event_id": "e2", "title": "Swimming"},
             "asked": [], "calendar_context": {}}
    turn = collect_service.collect(user, app.config, "that one", state, now=NOW)
    assert turn["reply"] == "delete_scope"

    turn2 = collect_service.collect(user, app.config, "just this one", turn["state"], now=NOW)
    assert turn2["complete"] is True and turn2["executed"] is True
    assert captured["params"]["delete_scope"] == "instance"


def test_execute_cancel_honors_delete_scope_end_to_end(app, make_user, connect_account, monkeypatch):
    """The seam that matters for a destructive op: the ``delete_scope`` compiled
    into the payload survives the execute dispatch into the connector. Here
    scope="series" on a recurring instance must delete the *master*, proving the
    key arrived (a dropped key would default to "instance" and delete one day)."""
    user = make_user()
    _connect_calendar(user, connect_account)
    from app.integrations.google.calendar_connector import CalendarConnector

    calls: dict = {}

    class Svc:
        def events(self):
            return self

        def get(self, calendarId, eventId):
            body = ({"id": "inst1", "recurringEventId": "mast",
                     "start": {"dateTime": "2026-07-20T09:00:00+05:30"}}
                    if eventId == "inst1" else
                    {"id": "mast", "recurrence": ["RRULE:FREQ=WEEKLY;BYDAY=MO"],
                     "start": {"dateTime": "2026-07-01T09:00:00+05:30"}})
            return type("R", (), {"execute": lambda _s: body})()

        def delete(self, calendarId, eventId, sendUpdates):
            calls["deleted"] = eventId
            return type("R", (), {"execute": lambda _s: {}})()

    monkeypatch.setattr(CalendarConnector, "_service", lambda self: Svc())

    from app.automation import execution_policy
    execution_policy.run(
        user, "calendar_cancel_event",
        {"calendar_id": "primary", "event_id": "inst1", "title": "Swimming", "delete_scope": "series"},
        confirmed=True,
    )
    assert calls["deleted"] == "mast"


def test_collect_when_am_i_free_returns_day_wide_gaps(app, make_user, connect_account, monkeypatch):
    user = make_user()
    _connect_calendar(user, connect_account)
    monkeypatch.setattr(
        calendar_flow, "list_events_between",
        lambda u, provider, start, end: [
            {"id": "a", "summary": "Standup",
             "start": {"dateTime": "2026-07-16T07:00:00+05:30"},
             "end": {"dateTime": "2026-07-16T08:00:00+05:30"}},
        ],
    )
    turn = collect_service.collect(user, app.config, "when am I free tomorrow", None, now=NOW)
    assert turn["reply"] == "free_time"
    assert "free" in turn["message"].lower()
    # Busy 7–8am → the day-wide gap begins at 8 AM (not a canned 9–10 window).
    assert "8 AM" in turn["message"]


def test_collect_non_recurring_delete_has_no_scope_prompt(app, make_user, connect_account, monkeypatch):
    user = make_user()
    _connect_calendar(user, connect_account)
    monkeypatch.setattr(calendar_flow, "search_events_for_resolution",
                        lambda *a, **k: [{"id": "s9", "summary": "Dentist",
                                          "start": {"dateTime": "2026-07-20T09:00:00+05:30"},
                                          "end": {"dateTime": "2026-07-20T10:00:00+05:30"}}])
    monkeypatch.setattr(calendar_flow, "recurrence_info",
                        lambda *a, **k: {"is_recurring": False, "recurring_event_id": None})
    captured = _spy_execute(monkeypatch)

    turn = collect_service.collect(user, app.config, "delete dentist", None, now=NOW)
    assert turn["complete"] is True and turn["executed"] is True
    assert turn.get("reply") != "delete_scope"
    assert captured["params"]["event_id"] == "s9"
    assert "delete_scope" not in captured["params"]


# --- collect-level: "I will manage" does not re-prompt the conflict ---------

def test_collect_conflict_i_will_manage_creates_without_reprompt(app, make_user, connect_account, monkeypatch):
    user = make_user()
    _connect_calendar(user, connect_account)
    monkeypatch.setattr(
        calendar_flow, "list_events_between",
        lambda u, provider, start, end: [
            {"id": "x", "summary": "Interview",
             "start": {"dateTime": "2026-07-15T15:00:00+05:30"},
             "end": {"dateTime": "2026-07-15T16:05:00+05:30"}},
        ],
    )
    captured = _spy_execute(monkeypatch)
    turn1 = collect_service.collect(
        user, app.config, "book hospital appointment today at 4pm for 30 minutes", None, now=NOW)
    assert turn1["reply"] == "schedule_conflict"

    turn2 = collect_service.collect(user, app.config, "I will manage", turn1["state"], now=NOW)
    assert turn2["complete"] is True and turn2["executed"] is True
    assert turn2.get("reply") != "schedule_conflict"
    assert captured["params"]["start"] == "2026-07-15T16:00:00"
