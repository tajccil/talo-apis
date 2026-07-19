"""TALO checks the existing calendar before creating a new event, instead of
creating blindly -- an overlap, a back-to-back gap, a likely duplicate, or an
unusual hour gets a friendly confirmation prompt with concrete options, never
a silent create. See ``app.automation.conflict_check`` and the
``_CONFLICT_CHECKED_TOOLS`` branch in ``collect_service._collect_impl``.
"""
from __future__ import annotations

from datetime import datetime

from zoneinfo import ZoneInfo

from app.automation import calendar_flow, collect_service, conflict_check
from tests.test_event_resolution import _mock_calendar_list
from app.integrations.core import scope_registry

TZ = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 7, 15, 10, 0, tzinfo=TZ)


def _event(summary, start_iso, end_iso, location=None):
    return {
        "id": summary.lower().replace(" ", "-"),
        "summary": summary,
        "start": {"dateTime": start_iso},
        "end": {"dateTime": end_iso},
        "location": location,
    }


# --- priority classification -------------------------------------------------

def test_medical_and_interview_outrank_a_plain_meeting():
    hospital_rank, _ = conflict_check.classify_priority("Hospital appointment")
    interview_rank, _ = conflict_check.classify_priority("Interview")
    meeting_rank, _ = conflict_check.classify_priority("Team sync")
    personal_rank, _ = conflict_check.classify_priority("Coffee with Sam")
    assert hospital_rank < interview_rank < meeting_rank < personal_rank


# --- check(): each conflict kind, via a monkeypatched event list -----------

def test_overlap_detected_and_suggests_a_free_slot(monkeypatch):
    monkeypatch.setattr(
        calendar_flow, "list_events_between",
        lambda user, provider, start, end: [
            _event("Interview", "2026-07-15T15:00:00+05:30", "2026-07-15T16:05:00+05:30"),
        ],
    )
    payload = {"title": "Hospital appointment", "start": "2026-07-15T16:00:00",
               "end": "2026-07-15T16:30:00", "timezone": "Asia/Kolkata"}
    result = conflict_check.check(None, "google", payload, TZ)
    assert result["kind"] == "overlap"
    assert "Interview" in result["message"]
    assert "3 PM to 4:05 PM" in result["message"]
    assert result["suggested_start"] == "2026-07-15T16:05:00+05:30"
    assert {"id": "use_slot", "label": "Use 4:05 PM to 4:35 PM instead"} in result["options"]


def test_overlap_with_no_free_slot_still_offers_proceed_and_cancel(monkeypatch):
    # The whole workday is packed -- no gap big enough for the new event.
    monkeypatch.setattr(
        calendar_flow, "list_events_between",
        lambda user, provider, start, end: [
            _event("Busy block", "2026-07-15T08:00:00+05:30", "2026-07-15T21:00:00+05:30"),
        ],
    )
    payload = {"title": "Quick sync", "start": "2026-07-15T12:00:00",
               "end": "2026-07-15T12:30:00", "timezone": "Asia/Kolkata"}
    result = conflict_check.check(None, "google", payload, TZ)
    assert result["kind"] == "overlap"
    assert result["suggested_start"] is None
    ids = {o["id"] for o in result["options"]}
    assert ids == {"proceed", "cancel"}


def test_duplicate_title_same_day_flagged_even_without_overlap(monkeypatch):
    monkeypatch.setattr(
        calendar_flow, "list_events_between",
        lambda user, provider, start, end: [
            _event("Team Sync", "2026-07-15T09:00:00+05:30", "2026-07-15T09:30:00+05:30"),
        ],
    )
    payload = {"title": "Team Sync", "start": "2026-07-15T18:00:00",
               "end": "2026-07-15T18:30:00", "timezone": "Asia/Kolkata"}
    result = conflict_check.check(None, "google", payload, TZ)
    assert result["kind"] == "duplicate"
    assert "already have a similar event" in result["message"]


def test_back_to_back_suggests_a_buffer(monkeypatch):
    monkeypatch.setattr(
        calendar_flow, "list_events_between",
        lambda user, provider, start, end: [
            _event("Client Call", "2026-07-15T14:00:00+05:30", "2026-07-15T15:00:00+05:30", location="Office"),
        ],
    )
    payload = {"title": "Design Review", "start": "2026-07-15T15:00:00",
               "end": "2026-07-15T16:00:00", "timezone": "Asia/Kolkata", "location": "Zoom"}
    result = conflict_check.check(None, "google", payload, TZ)
    assert result["kind"] == "back_to_back"
    assert "different location" in result["message"]
    assert {"id": "add_buffer", "label": "Add a 15-minute buffer"} in result["options"]


def test_late_night_asks_but_never_blocks(monkeypatch):
    monkeypatch.setattr(calendar_flow, "list_events_between", lambda *a, **k: [])
    payload = {"title": "Ops call", "start": "2026-07-15T23:30:00",
               "end": "2026-07-16T00:00:00", "timezone": "Asia/Kolkata"}
    result = conflict_check.check(None, "google", payload, TZ)
    assert result["kind"] == "late_night"
    assert "intentional" in result["message"]


def test_early_morning_asks(monkeypatch):
    monkeypatch.setattr(calendar_flow, "list_events_between", lambda *a, **k: [])
    payload = {"title": "Standup", "start": "2026-07-15T05:00:00",
               "end": "2026-07-15T05:30:00", "timezone": "Asia/Kolkata"}
    result = conflict_check.check(None, "google", payload, TZ)
    assert result["kind"] == "early_morning"


def test_weekend_work_meeting_asks(monkeypatch):
    monkeypatch.setattr(calendar_flow, "list_events_between", lambda *a, **k: [])
    # 2026-07-18 is a Saturday.
    payload = {"title": "Sprint Planning", "start": "2026-07-18T10:00:00",
               "end": "2026-07-18T11:00:00", "timezone": "Asia/Kolkata"}
    result = conflict_check.check(None, "google", payload, TZ)
    assert result["kind"] == "weekend"


def test_weekend_personal_event_is_not_flagged(monkeypatch):
    """The weekend check only applies to work-ish (client/medium) events --
    a personal Saturday plan shouldn't get second-guessed."""
    monkeypatch.setattr(calendar_flow, "list_events_between", lambda *a, **k: [])
    payload = {"title": "Birthday party", "start": "2026-07-18T10:00:00",
               "end": "2026-07-18T11:00:00", "timezone": "Asia/Kolkata"}
    assert conflict_check.check(None, "google", payload, TZ) is None


def test_unusually_long_event_asks(monkeypatch):
    monkeypatch.setattr(calendar_flow, "list_events_between", lambda *a, **k: [])
    payload = {"title": "Workshop", "start": "2026-07-15T09:00:00",
               "end": "2026-07-15T17:00:00", "timezone": "Asia/Kolkata"}
    result = conflict_check.check(None, "google", payload, TZ)
    assert result["kind"] == "too_long"


def test_clean_schedule_raises_nothing(monkeypatch):
    monkeypatch.setattr(calendar_flow, "list_events_between", lambda *a, **k: [])
    payload = {"title": "Coffee with Sam", "start": "2026-07-15T16:00:00",
               "end": "2026-07-15T16:30:00", "timezone": "Asia/Kolkata"}
    assert conflict_check.check(None, "google", payload, TZ) is None


def test_all_day_events_are_skipped():
    payload = {"title": "Company Holiday", "all_day_date": "2026-07-15"}
    assert conflict_check.check(None, "google", payload, TZ) is None


def test_a_broken_calendar_read_never_blocks_scheduling(monkeypatch):
    """check() itself swallows a failed calendar read (belt-and-suspenders
    with collect_service's own try/except around the whole call) -- a
    transient Google/Graph error must never turn into a blocked request."""
    def _boom(*a, **k):
        raise RuntimeError("Google is down")
    monkeypatch.setattr(calendar_flow, "list_events_between", _boom)
    payload = {"title": "Anything", "start": "2026-07-15T16:00:00",
               "end": "2026-07-15T16:30:00", "timezone": "Asia/Kolkata"}
    assert conflict_check.check(None, "google", payload, TZ) is None


# --- interpret_reply(): mapping a free-form answer to one action -----------

def test_interpret_reply_recognises_proceed_use_slot_and_cancel():
    pending = {"kind": "overlap", "suggested_start": "2026-07-15T16:05:00+05:30",
               "suggested_end": "2026-07-15T16:35:00+05:30"}
    assert conflict_check.interpret_reply("schedule it anyway", pending)["action"] == "proceed"
    assert conflict_check.interpret_reply("yes", pending)["action"] == "proceed"
    assert conflict_check.interpret_reply("use that slot", pending)["action"] == "use_slot"
    assert conflict_check.interpret_reply("never mind", pending)["action"] == "cancel"
    assert conflict_check.interpret_reply("no", pending)["action"] == "cancel"


def test_interpret_reply_treats_a_new_time_as_unclear():
    pending = {"kind": "overlap", "suggested_start": None, "suggested_end": None}
    assert conflict_check.interpret_reply("make it 6pm instead", pending)["action"] == "unclear"


def test_interpret_reply_buffer_only_applies_to_back_to_back():
    overlap_pending = {"kind": "overlap"}
    back_to_back_pending = {"kind": "back_to_back"}
    assert conflict_check.interpret_reply("add a buffer", overlap_pending)["action"] == "unclear"
    assert conflict_check.interpret_reply("add a buffer", back_to_back_pending)["action"] == "add_buffer"


# --- end-to-end through collect_service.collect() ---------------------------

def _connect_calendar(user, connect_account):
    connect_account(user, scope_registry.scopes_for("calendar"))


def test_collect_pauses_on_conflict_then_uses_suggested_slot(app, make_user, connect_account, monkeypatch):
    user = make_user()
    _connect_calendar(user, connect_account)
    _mock_calendar_list(monkeypatch, [])  # so the resolved create actually executes
    monkeypatch.setattr(
        calendar_flow, "list_events_between",
        lambda u, provider, start, end: [
            _event("Interview", "2026-07-15T15:00:00+05:30", "2026-07-15T16:05:00+05:30"),
        ],
    )

    turn1 = collect_service.collect(
        user, app.config, "book hospital appointment today at 4pm for 30 minutes", None, now=NOW,
    )
    assert turn1["complete"] is False
    assert turn1["reply"] == "schedule_conflict"
    assert "Interview" in turn1["ask"]

    turn2 = collect_service.collect(
        user, app.config, "use that slot", turn1["state"], now=NOW,
    )
    assert turn2["complete"] is True
    # The suggested slot's time flows into the executed event.
    assert turn2["executed"] is True
    assert turn2["result"]["start"] == "2026-07-15T16:05:00"
    assert turn2["result"]["end"] == "2026-07-15T16:35:00"


def test_collect_conflict_proceed_anyway_keeps_the_original_time(app, make_user, connect_account, monkeypatch):
    user = make_user()
    _connect_calendar(user, connect_account)
    _mock_calendar_list(monkeypatch, [])  # so the resolved create actually executes
    monkeypatch.setattr(
        calendar_flow, "list_events_between",
        lambda u, provider, start, end: [
            _event("Interview", "2026-07-15T15:00:00+05:30", "2026-07-15T16:05:00+05:30"),
        ],
    )

    turn1 = collect_service.collect(
        user, app.config, "book hospital appointment today at 4pm for 30 minutes", None, now=NOW,
    )
    turn2 = collect_service.collect(user, app.config, "schedule it anyway", turn1["state"], now=NOW)
    assert turn2["complete"] is True
    assert turn2["executed"] is True
    assert turn2["result"]["start"] == "2026-07-15T16:00:00"
    assert turn2["result"]["end"] == "2026-07-15T16:30:00"


def test_collect_conflict_cancel_abandons_the_request(app, make_user, connect_account, monkeypatch):
    user = make_user()
    _connect_calendar(user, connect_account)
    monkeypatch.setattr(
        calendar_flow, "list_events_between",
        lambda u, provider, start, end: [
            _event("Interview", "2026-07-15T15:00:00+05:30", "2026-07-15T16:05:00+05:30"),
        ],
    )

    turn1 = collect_service.collect(
        user, app.config, "book hospital appointment today at 4pm for 30 minutes", None, now=NOW,
    )
    turn2 = collect_service.collect(user, app.config, "never mind", turn1["state"], now=NOW)
    assert turn2["matched"] is False
    assert turn2["reply"] == "conflict_cancelled"


def test_collect_skips_conflict_check_when_not_connected(app, make_user, monkeypatch):
    """No live calendar to check -- the request completes normally (the
    existing 'connect this service' prompt takes over at execute time, not
    here); the conflict check must never crash or block on this path."""
    user = make_user()
    monkeypatch.setattr(
        calendar_flow, "list_events_between",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not be called when unconnected")),
    )
    turn1 = collect_service.collect(
        user, app.config, "book hospital appointment today at 4pm for 30 minutes", None, now=NOW,
    )
    assert turn1["complete"] is True
    assert turn1["connected"] is False
