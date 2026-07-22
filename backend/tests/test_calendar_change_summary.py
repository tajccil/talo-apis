"""Regression tests for the contact-resolution + calendar update/read fixes:

#1 search only the extracted name        #5/#8 read-only questions never update
#2/#3 rank + filter contacts             #6 correct AM/PM (offset-aware)
#4 full update reply                     #7 answer follow-ups from the snapshot
#9 before/after change summary

Deterministic paths (LLM off).
"""
from __future__ import annotations

from datetime import datetime

from app.automation import action_summary as summ
from app.automation import collect_service as cs
from app.automation import event_resolution as er
from app.integrations.core import scope_registry
from app.integrations.google.calendar_connector import CalendarConnector
from app.models.conversation import Conversation
from app.services import sender_resolution_service as srs

NOW = datetime(2026, 7, 23, 9, 0)


# ---------------- #1 extract only the contact name ----------------

def test_clean_person_hint_strips_filler():
    assert cs._clean_person_hint("rizwan in that") == "rizwan"
    assert cs._clean_person_hint("shruthi to the meeting") == "shruthi"
    assert cs._clean_person_hint("jagan") == "jagan"
    assert cs._clean_person_hint("rizwan into this event") == "rizwan"
    assert cs._clean_person_hint("nidhi from the meeting") == "nidhi"
    assert cs._clean_person_hint("shruthi maleyur to the event") == "shruthi maleyur"
    assert cs._clean_person_hint("the meeting") == ""
    assert cs._clean_person_hint("rizwan@x.com in that") == "rizwan@x.com"


def test_follow_up_remove_with_from_the_meeting_is_attendee_removal():
    ctx = {}
    er.remember_event(ctx, "last_created_event", {
        "id": "e1", "summary": "M", "provider": "google", "calendar_id": "primary",
        "attendees": ["nidhi@x.com"]})
    fu = cs._follow_up_calendar_intent("remove nidhi from the meeting", ctx)
    assert fu and fu["op"] == "remove" and fu["name"] == "nidhi"
    # But "remove the meeting" / "remove it" is a cancel, not an attendee removal.
    assert cs._follow_up_calendar_intent("remove the meeting", ctx) is None
    assert cs._follow_up_calendar_intent("remove it", ctx) is None


# ---------------- #2/#3 rank + filter contacts ----------------

def test_is_automated_address():
    for e in ("noreply@google.com", "calendar-notification@google.com",
              "mailer-daemon@x.com", "comments-noreply@docs.google.com",
              "account-security-noreply@accountprotection.microsoft.com",
              "room@resource.calendar.google.com"):
        assert srs._is_automated_address(e), e
    for e in ("rizwan@gmail.com", "sheik.rizwan@cortexcraft.ai", "support@acme.com"):
        assert not srs._is_automated_address(e), e


def test_attendee_resolution_ranks_contacts_and_drops_noise(monkeypatch):
    monkeypatch.setattr(srs, "_search_google_contacts", lambda u, h: [
        {"name": "Rizwan", "emails": ["rizwanashu625@gmail.com"]},          # exact
        {"name": "Sheik Rizwan", "emails": ["sheik.rizwan@cortexcraft.ai"]},  # partial
        {"name": "noreply", "emails": ["noreply@google.com"]},              # noise (also non-match)
    ])
    monkeypatch.setattr(srs, "_search_outlook_contacts", lambda u, h: [])
    # Person DB / mail add an automated address that must be filtered out.
    monkeypatch.setattr(srs, "_person_db_ranked", lambda u, h: [
        {"name": "Rizwan Notify", "emails": ["notifications@rizwan.io"]}])
    monkeypatch.setattr(srs, "_live_search_gmail", lambda u, h: [
        {"name": "MAILER-DAEMON", "emails": ["mailer-daemon@x.com"]}])
    monkeypatch.setattr(srs, "_live_search_outlook_mail", lambda u, h: [])

    out = srs.resolve_person_candidates(object(), "rizwan", include_contacts=True)
    emails = [e for c in out for e in c["emails"]]
    assert emails[0] == "rizwanashu625@gmail.com"          # exact Google Contact ranks first
    assert "sheik.rizwan@cortexcraft.ai" in emails          # partial contact kept
    assert "noreply@google.com" not in emails               # automated dropped
    assert "notifications@rizwan.io" not in emails
    assert "mailer-daemon@x.com" not in emails


def test_mail_search_path_unchanged(monkeypatch):
    # include_contacts=False keeps the Person-DB-first cascade (no contacts call).
    monkeypatch.setattr(srs, "find_matching_senders",
                        lambda u, h: [{"name": "Cached", "emails": ["c@x.com"]}])
    monkeypatch.setattr(srs, "_search_contacts",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no contacts on mail path")))
    assert srs.resolve_person_candidates(object(), "x") == [{"name": "Cached", "emails": ["c@x.com"]}]


# ---------------- #4/#6/#9 formatting + change summary ----------------

_B = {"summary": "Project Sync", "start": {"dateTime": "2026-07-23T18:45:00+05:30"},
      "end": {"dateTime": "2026-07-23T19:00:00+05:30"}, "attendees": [{"email": "nidhi@example.com"}]}
_A = {"summary": "Project Sync", "start": {"dateTime": "2026-07-23T20:00:00+05:30"},
      "end": {"dateTime": "2026-07-23T21:00:00+05:30"}, "attendees": [{"email": "rizwan@example.com"}]}


def test_offset_aware_time_is_pm_not_am():
    assert summ._time12({"dateTime": "2026-07-23T18:45:00+05:30"}) == "6:45 PM"
    assert "6:45 PM" in summ.format_event_details(_B)


def test_describe_event_changes_reports_only_changed_fields():
    changes = summ.describe_event_changes(_B, _A)
    assert "Time: 6:45 PM–7:00 PM → 8:00 PM–9:00 PM" in changes
    assert any("Added attendee: Rizwan <rizwan@example.com>" == c for c in changes)
    assert any("Removed attendee: Nidhi <nidhi@example.com>" == c for c in changes)
    # Title unchanged -> not reported.
    assert not any(c.startswith("Title:") for c in changes)
    # No-op update -> no changes.
    assert summ.describe_event_changes(_A, _A) == []


def test_update_reply_and_delete_reply():
    up = summ.update_reply(_B, _A)
    assert up.startswith("Updated successfully.") and "Changes made:" in up and "Current event:" in up
    dl = summ.delete_reply(_B)
    assert dl.startswith("Event deleted successfully.") and "Deleted event:" in dl
    assert "removed from your calendar" in dl


def test_change_answer_no_changes():
    assert summ.change_answer(_A, _A) == "No changes have been made to this event since it was created."


# ---------------- #5/#7/#8 read-only questions never update ----------------

class _Exec:
    def __init__(self, d): self._d = d
    def execute(self): return self._d


def _wire(monkeypatch, store, log):
    class _E:
        def get(self, calendarId=None, eventId=None):
            return _Exec(store.get(eventId, {"id": eventId, "attendees": []}))
        def patch(self, calendarId=None, eventId=None, body=None, sendUpdates=None):
            log.append("patch")
            store.setdefault(eventId, {"id": eventId}).update(body)
            return _Exec({"id": eventId, **store[eventId]})
        def insert(self, **k):
            log.append("insert")
            return _Exec({"id": "NEW"})
        def list(self, **k): return _Exec({"items": list(store.values())})
    class Svc:
        def events(self): return _E()
    monkeypatch.setattr(CalendarConnector, "_service", lambda self: Svc())


def _seed(user):
    cid = str(Conversation(user_id=str(user.id)).save().id)
    ctx = {}
    er.remember_event(ctx, "last_created_event", {
        "id": "evt1", "summary": "Project Sync", "calendar_id": "primary", "provider": "google",
        "start": {"dateTime": "2026-07-23T18:45:00+05:30"},
        "end": {"dateTime": "2026-07-23T19:00:00+05:30"}, "attendees": ["nidhi@x.com"]})
    return cid, ctx


def _detail_store():
    return {"evt1": {"id": "evt1", "summary": "Project Sync",
                     "start": {"dateTime": "2026-07-23T18:45:00+05:30"},
                     "end": {"dateTime": "2026-07-23T19:00:00+05:30"},
                     "attendees": [{"email": "nidhi@x.com"}]}}


def test_show_event_details_reads_not_updates(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    cid, ctx = _seed(user)
    log = []
    _wire(monkeypatch, _detail_store(), log)
    for msg in ("show me the event details", "i need to see the timings of the event"):
        r = cs.collect(user, app.config, msg, state={"calendar_context": ctx}, now=NOW, conversation_id=cid)
        assert r["reply"] == "event_details", (msg, r)
        assert r.get("tool") != "calendar_update_event"
        assert "6:45 PM" in r["message"]  # correct AM/PM, real datetime
    assert "patch" not in log and "insert" not in log  # never modified the event


def test_update_reply_includes_change_summary_and_details(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    cid, ctx = _seed(user)
    log = []
    _wire(monkeypatch, _detail_store(), log)
    # Add an attendee (an unambiguous roster change) -> the update reply carries a
    # change summary + current event, and the before/after snapshot is stored.
    r = cs.collect(user, app.config, "add rizwan@example.com",
                   state={"calendar_context": ctx}, now=NOW, conversation_id=cid)
    assert r.get("executed") is True and r.get("tool") == "calendar_update_event", r
    assert "patch" in log and "insert" not in log
    msg = r.get("summary") or ""
    assert msg.startswith("Updated successfully.") and "Changes made:" in msg
    assert "Added attendee: Rizwan <rizwan@example.com>" in msg
    assert "Current event:" in msg
    # A subsequent "what did you change?" answers from the stored snapshot (#7),
    # never re-running an update.
    log.clear()
    r2 = cs.collect(user, app.config, "what did you change", state={}, now=NOW, conversation_id=cid)
    assert r2["reply"] == "event_changes" and "rizwan@example.com" in r2["message"]
    assert not log


def test_what_did_you_update_answers_from_snapshot(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    cid, ctx = _seed(user)
    # Simulate a completed update having stored a before/after snapshot.
    ctx["last_change"] = {"before": _B, "after": _A}
    cs._remember_calendar_context(cid, ctx)
    log = []
    _wire(monkeypatch, _detail_store(), log)
    for msg in ("can you show me what you updated", "what changed", "what are the updated timings"):
        r = cs.collect(user, app.config, msg, state={"calendar_context": ctx}, now=NOW, conversation_id=cid)
        assert r.get("tool") != "calendar_update_event", (msg, r)
        assert r["reply"] == "event_changes", (msg, r)
        assert "8:00 PM" in r["message"] or "Rizwan" in r["message"]
    assert "patch" not in log and "insert" not in log
