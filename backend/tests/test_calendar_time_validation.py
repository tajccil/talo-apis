"""Calendar time-sanity validation: no events in the past, no inverted or
zero-length durations — enforced BEFORE a payload is built or the connector is
called (spec items #10 and #11).

Unit tests pin ``intent_schemas.calendar_time_errors`` (which controls ``now``
precisely); the end-to-end tests drive ``/api/automation/collect`` with absolute
far-past / far-future dates so they never flake across the UTC/timezone boundary.
"""
from datetime import datetime

from zoneinfo import ZoneInfo

from app.automation import intent_schemas as S

NOW = datetime(2026, 7, 14, 15, 0, tzinfo=ZoneInfo("Asia/Kolkata"))


def _errs(collected, allow_past=False):
    return S.calendar_time_errors(collected, NOW, allow_past=allow_past)


# --- past date / past time (#10) -------------------------------------------

def test_past_date_is_rejected():
    assert _errs({"startDate": "2026-07-10", "startTime": "11:00"}) == [S.PAST_DATE_MSG]


def test_past_date_without_a_time_is_still_rejected():
    assert _errs({"startDate": "2020-01-01"}) == [S.PAST_DATE_MSG]


def test_past_time_today_is_rejected():
    # NOW is 15:00; 11:00 today has already passed.
    assert _errs({"startDate": "2026-07-14", "startTime": "11:00"}) == [S.PAST_TIME_MSG]


def test_future_time_today_is_allowed():
    assert _errs({"startDate": "2026-07-14", "startTime": "17:00", "duration": "60"}) == []


def test_future_date_is_allowed():
    assert _errs({"startDate": "2026-07-15", "startTime": "11:00", "endTime": "12:00"}) == []


def test_allow_past_flag_opts_out_of_the_past_check():
    assert _errs({"startDate": "2020-01-01", "startTime": "11:00"}, allow_past=True) == []


# --- inverted / zero / negative duration (#11) -----------------------------

def test_end_before_start_is_rejected():
    assert _errs({"startDate": "2026-07-15", "startTime": "11:30", "endTime": "11:00"}) == [
        S.INVERTED_END_MSG
    ]


def test_equal_start_and_end_is_rejected():
    assert _errs({"startDate": "2026-07-15", "startTime": "11:00", "endTime": "11:00"}) == [
        S.INVERTED_END_MSG
    ]


def test_negative_duration_is_rejected():
    assert _errs({"startDate": "2026-07-15", "startTime": "11:00", "duration": -30}) == [
        S.ZERO_DURATION_MSG
    ]


def test_overnight_event_with_explicit_end_date_is_allowed():
    assert _errs({
        "startDate": "2026-07-15", "startTime": "23:00",
        "endDate": "2026-07-16", "endTime": "01:00",
    }) == []


def test_title_only_update_has_nothing_to_validate():
    assert _errs({"newTitle": "Fried groceries"}) == []


def test_past_check_short_circuits_before_duration_check():
    # A past event should report the past error, not also complain about times.
    assert _errs({"startDate": "2020-01-01", "startTime": "11:30", "endTime": "11:00"}) == [
        S.PAST_DATE_MSG
    ]


# --- end-to-end through /api/automation/collect ----------------------------

def _collect(client, headers, message, state=None):
    return client.post(
        "/api/automation/collect",
        json={"message": message, "state": state},
        headers=headers,
    ).get_json()


def test_collect_rejects_a_past_event(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    r = _collect(client, headers,
                 "schedule a meeting called Standup on 2020-01-01 at 11 am for 1 hour")
    assert r["intent"] == "create_calendar_event"
    assert r["complete"] is False
    assert r.get("message") == S.PAST_DATE_MSG


def test_collect_rejects_an_inverted_time_window(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    r = _collect(client, headers,
                 "schedule a meeting called Standup on 2035-06-01 from 11:30 am to 11:00 am")
    assert r["complete"] is False
    assert r.get("message") == S.INVERTED_END_MSG


def test_collect_allows_a_valid_future_event(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    r = _collect(client, headers,
                 "schedule a meeting called Standup on 2035-06-01 from 11:00 am to 12:00 pm")
    assert r["intent"] == "create_calendar_event"
    assert r["complete"] is True
    assert r["mode"] == "write"
    assert r["payload"]["start"] == "2035-06-01T11:00:00"
    assert r["payload"]["end"] == "2035-06-01T12:00:00"
