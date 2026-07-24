"""P0: structured reply kinds must always carry human message/ask."""
from app.automation import collect_service as cs


def test_ensure_nonempty_fills_executed_from_summary():
    out = cs._ensure_nonempty_reply(
        {"matched": True, "complete": True, "reply": "executed", "summary": "Created task X."}
    )
    assert out["message"] == "Created task X."
    assert out["reply"] == "executed"


def test_ensure_nonempty_maps_bare_attendee_confirm():
    out = cs._ensure_nonempty_reply({"matched": False, "reply": "attendee_confirm"})
    assert out["message"]
    assert "attendee" in out["message"].lower() or "confirm" in out["message"].lower()
    assert out["message"] != "attendee_confirm"


def test_ensure_nonempty_maps_gmail_read_only():
    out = cs._ensure_nonempty_reply({"matched": False, "reply": "gmail_read_only"})
    assert "can't send" in out["message"].lower() or "read-only" in out["message"].lower()
    assert out["message"] != "gmail_read_only"


def test_ensure_nonempty_maps_contacts_search():
    out = cs._ensure_nonempty_reply({"matched": False, "reply": "contacts_search"})
    assert out["message"] != "contacts_search"
    assert len(out["message"]) > 0


def test_ensure_nonempty_preserves_existing_message():
    prompt = "Did you mean Jagan (jagan@example.com)?"
    out = cs._ensure_nonempty_reply(
        {"matched": False, "reply": "attendee_confirm", "message": prompt}
    )
    assert out["message"] == prompt


def test_ensure_nonempty_keeps_write_confirm_without_forcing_matched_false():
    out = cs._ensure_nonempty_reply(
        {
            "matched": True,
            "complete": True,
            "payload": {"title": "Standup"},
            "tool": "calendar_create_event",
        }
    )
    assert out["matched"] is True
    assert out["payload"]["title"] == "Standup"


def test_ensure_nonempty_fills_kind_even_when_matched_complete():
    """executed without message but with kind still gets human copy before early exit."""
    out = cs._ensure_nonempty_reply(
        {"matched": True, "complete": True, "reply": "executed"}
    )
    assert out["message"] == cs._KIND_HUMAN_COPY["executed"]
    assert out["matched"] is True
