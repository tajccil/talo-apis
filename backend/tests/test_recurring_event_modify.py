"""Modifying a recurring event replaces its rule instead of leaving the old one.

Covers the core of the "intelligent recurring events" work:
- a day-only change ("make it Tuesday") merges onto the event's existing rule so
  the old weekly-Thursday RRULE is REPLACED, never left in place (Goal 5/9);
- the change is applied to the series *master*, not a single instance, so no
  duplicate/exception event is created (Goal 9);
- a non-1 interval ("every other Thursday") is carried forward on a day change;
- the recurrence-only patch carries just the recurrence, so the API merge leaves
  attendees / reminders / location untouched (Goal 9);
- nth-weekday rules ("every first Monday") round-trip through the RRULE.
"""
from app.integrations.google import calendar_connector as cc
from app.integrations.google.calendar_connector import CalendarConnector
from app.integrations.core import scope_registry


class _Exec:
    def __init__(self, data):
        self._data = data

    def execute(self):
        return self._data


class _FakeEvents:
    """Records the last patch() and answers get() from a fixed event map."""

    def __init__(self, store, patched):
        self._store = store
        self._patched = patched

    def get(self, calendarId=None, eventId=None):
        return _Exec(self._store[eventId])

    def patch(self, calendarId=None, eventId=None, body=None, sendUpdates=None):
        self._patched.append({"event_id": eventId, "body": body})
        return _Exec({"id": eventId, "summary": self._store.get(eventId, {}).get("summary"),
                      "htmlLink": "http://x"})

    def freebusy(self):  # pragma: no cover - not used here
        raise AssertionError


def _connector_with(monkeypatch, make_user, connect_account, store, patched):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    conn = CalendarConnector(user)

    class Svc:
        def events(self):
            return _FakeEvents(store, patched)

    monkeypatch.setattr(CalendarConnector, "_service", lambda self: Svc())
    return conn


# ---------------- pure RRULE round-trip / merge ----------------

def test_rrule_round_trips():
    for rrule in (
        "RRULE:FREQ=WEEKLY;BYDAY=TH",
        "RRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=SU",
        "RRULE:FREQ=MONTHLY;BYMONTHDAY=15",
        "RRULE:FREQ=MONTHLY;BYDAY=1MO",
        "RRULE:FREQ=DAILY;COUNT=10",
    ):
        assert cc._rrule_from_recurrence(cc._recurrence_from_rrule(rrule)) == rrule


def test_merge_day_only_change_replaces_the_day_and_keeps_interval():
    base = cc._recurrence_from_rrule("RRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=TH")
    merged = cc._merge_recurrence(base, {"days_of_week": ["tuesday"]})
    # New day, same fortnightly cadence — not two rules, one replaced rule.
    assert cc._rrule_from_recurrence(merged) == "RRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=TU"


# ---------------- _prepare_update behaviour ----------------

def test_day_only_change_merges_onto_existing_weekly_rule(monkeypatch, make_user, connect_account):
    patched = []
    store = {"gym": {"id": "gym", "summary": "Gym",
                     "recurrence": ["RRULE:FREQ=WEEKLY;BYDAY=TH"]}}
    conn = _connector_with(monkeypatch, make_user, connect_account, store, patched)

    # "make it Tuesday" -> partial recurrence, no frequency.
    result = conn.execute_approved_action(
        "update_event",
        {"event_id": "gym", "recurrence": {"days_of_week": ["tuesday"]}},
        confirmed=True,
    )
    body = patched[-1]["body"]
    assert body["recurrence"] == ["RRULE:FREQ=WEEKLY;BYDAY=TU"]
    # The merged rule comes back so the confirmation can name the new day.
    assert result["recurrence"] == {"freq": "weekly", "interval": 1,
                                    "days_of_week": ["tuesday"], "end": {"type": "never"}}
    # The old Thursday rule is gone — a single, replaced recurrence.
    assert body["recurrence"] != ["RRULE:FREQ=WEEKLY;BYDAY=TH"]
    # Only recurrence is patched, so the API merge preserves attendees/reminders/etc.
    assert set(body) == {"recurrence"}


def test_update_targets_the_series_master_not_a_single_instance(monkeypatch, make_user, connect_account):
    patched = []
    store = {
        "gym_20260716T070000Z": {"id": "gym_20260716T070000Z", "summary": "Gym",
                                 "recurringEventId": "gym"},
        "gym": {"id": "gym", "summary": "Gym", "recurrence": ["RRULE:FREQ=WEEKLY;BYDAY=TH"]},
    }
    conn = _connector_with(monkeypatch, make_user, connect_account, store, patched)

    conn.execute_approved_action(
        "update_event",
        {"event_id": "gym_20260716T070000Z", "recurrence": {"days_of_week": ["tuesday"]}},
        confirmed=True,
    )
    # Patched the master, never the instance — no exception/duplicate created.
    assert patched[-1]["event_id"] == "gym"
    assert patched[-1]["body"]["recurrence"] == ["RRULE:FREQ=WEEKLY;BYDAY=TU"]


def test_explicit_full_recurrence_replaces_without_a_fetch_merge(monkeypatch, make_user, connect_account):
    patched = []
    store = {"gym": {"id": "gym", "summary": "Gym", "recurrence": ["RRULE:FREQ=WEEKLY;BYDAY=TH"]}}
    conn = _connector_with(monkeypatch, make_user, connect_account, store, patched)

    # "change it to every fortnight on Tuesday" -> full rule, frequency present.
    conn.execute_approved_action(
        "update_event",
        {"event_id": "gym", "recurrence": {"freq": "weekly", "interval": 2, "days_of_week": ["tuesday"]}},
        confirmed=True,
    )
    assert patched[-1]["body"]["recurrence"] == ["RRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=TU"]
