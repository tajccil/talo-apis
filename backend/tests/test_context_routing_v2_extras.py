"""Calendar active-list analysis + contact ambiguity + TTL (PR4–PR6)."""
from datetime import datetime, timedelta, timezone

from app.automation import calendar_followup, conversation_state as cs


def test_analyze_cached_events_no_invention():
    events = [
        {"id": "1", "summary": "Standup", "start": {"dateTime": "2026-07-19T09:00:00+00:00"}},
        {"id": "2", "summary": "Client review", "start": {"dateTime": "2026-07-19T10:00:00+00:00"}},
    ]
    msg = calendar_followup.analyze_cached_events("which meeting is most important?", events)
    assert "Client review" in msg or "Standup" in msg
    assert "based on the titles" in msg.lower() or "titles" in msg.lower()


def test_calendar_analytical_detector():
    assert calendar_followup.is_analytical_calendar_followup("Where do I have conflicts?")
    assert calendar_followup.is_analytical_calendar_followup("which ones can I skip?")
    assert calendar_followup.is_analytical_calendar_followup("today's meetings") is False


def test_contact_ambiguity_message():
    contacts = [
        {"id": "1", "display_name": "Prakash A", "email": "a@x.com"},
        {"id": "2", "display_name": "Prakash B", "email": "b@x.com"},
    ]
    msg = cs.contact_ambiguity_message(contacts, "Prakash")
    assert "1." in msg and "2." in msg
    assert "Prakash" in msg


def test_prune_recent_result_sets_ttl():
    old = cs.ActiveResultSet(
        id="old", source="gmail", kind="email_list",
        created_at=(datetime.now(timezone.utc) - timedelta(hours=10)).isoformat(),
        last_referenced_at=(datetime.now(timezone.utc) - timedelta(hours=10)).isoformat(),
    )
    fresh = cs.ActiveResultSet(
        id="new", source="calendar", kind="calendar_event_list",
        created_at=datetime.now(timezone.utc).isoformat(),
        last_referenced_at=datetime.now(timezone.utc).isoformat(),
    )
    kept = cs.prune_recent_result_sets([old, fresh])
    assert [r.id for r in kept] == ["new"]


def test_contact_adapter_roundtrip():
    ctx = {
        "last_contact_results": [
            {"id": "c1", "display_name": "Ada", "email": "ada@x.com"},
        ],
    }
    ars = cs.contact_results_to_active_result_set(ctx)
    assert ars and ars.kind == "contact_list"
    back = cs.active_result_set_to_contact_results(ars)
    assert back[0]["id"] == "c1"
