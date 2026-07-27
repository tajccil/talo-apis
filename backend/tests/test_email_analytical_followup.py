"""Conversation-stateful analytical email follow-ups.

After an unread/list turn caches activeEmailResults, questions like
"Which should I read first?" / "Which need a reply?" / "Summarize them"
must analyse that cache — never invent a Gmail keyword search from
conversational filler. New retrieval criteria still search.
"""
from datetime import datetime

from app.automation import collect_service, email_flow, read_response
from app.integrations.core import scope_registry
from app.integrations.google.gmail_connector import GmailConnector
from app.models.conversation import Conversation

NOW = datetime(2026, 7, 19, 9, 0)
CFG: dict = {}

PERSONAL = {"from": "Prakash Mamidi <prakashmamidi@cortexcraft.com>",
            "subject": "HR Portal BRD review needed", "date": "2026-07-19"}
LINKEDIN = {"from": "LinkedIn <notifications-noreply@linkedin.com>",
            "subject": "You appeared in 9 searches", "date": "2026-07-19"}
NATALIE = {"from": "Natalie <natalie@example.com>",
           "subject": "Q3 planning notes", "date": "2026-07-18"}
MIXED = [PERSONAL, LINKEDIN, NATALIE]


def test_analytical_detector_positives():
    for phrase in (
        "Which ones should I deal with first?",
        "Which should I read first?",
        "Which need a reply?",
        "Which can wait?",
        "Prioritize them",
        "Summarize them",
        "Which need action today?",
        "Which one is most important?",
        "emails that need my immediate attention or a reply today?",
    ):
        assert email_flow.is_analytical_email_followup(phrase) is True, phrase


def test_analytical_detector_negatives():
    for phrase in (
        "Search emails from Natalie",
        "Find invoices from last week",
        "Open the second email",
        "Open the one from Natalie",
        "unread emails from yesterday",
        "any important email",  # Gmail is:important flag search
        "what's the weather today",
    ):
        assert email_flow.is_analytical_email_followup(phrase) is False, phrase


def test_analyze_cached_prioritizes_personal():
    msg = read_response.analyze_cached_emails(
        CFG, "Which ones should I deal with first?", MIXED,
    )
    assert "Prakash Mamidi" in msg
    assert "HR Portal BRD" in msg
    # Automated LinkedIn is not bulleted as top priority.
    assert "You appeared in 9 searches" not in msg


def _mock_unread_then_track(monkeypatch, page, *, natalie_page=None):
    """First unread listing returns ``page``; subsequent searches return
    ``natalie_page`` (or empty). Records every Gmail read action."""
    calls = []

    def fake_exec(self, action, params):
        calls.append((action, params.get("query"), params.get("message_id")))
        if action in ("search_messages", "list_unread"):
            q = (params.get("query") or "").lower()
            rows = page
            if natalie_page is not None and "natalie" in q:
                rows = natalie_page
            elif natalie_page is not None and calls and action == "search_messages" and "is:unread" not in q:
                # Non-unread follow-up search (e.g. from:Natalie).
                if "natalie" in q or 'from:' in q:
                    rows = natalie_page
            return {
                "query": params.get("query"), "count": len(rows),
                "messages": [{**m, "id": f"m{i}", "thread_id": f"t{i}"}
                             for i, m in enumerate(rows)],
            }
        if action == "count_messages":
            return {"query": params.get("query"), "count": len(page)}
        if action == "read_message":
            mid = params.get("message_id")
            for i, m in enumerate(page):
                if f"m{i}" == mid:
                    return {**m, "id": mid, "body": "Body text.", "attachments": []}
            return {"id": mid, "from": "x", "subject": "y", "body": "", "attachments": []}
        return {"messages": []}

    monkeypatch.setattr(GmailConnector, "execute_read_action", fake_exec)
    return calls


def _unread_turn(user, app, conv_id, monkeypatch, page=MIXED):
    calls = _mock_unread_then_track(monkeypatch, page)
    r1 = collect_service.collect(
        user, app.config, "what are my unread emails?",
        state={}, conversation_id=conv_id, now=NOW,
    )
    assert r1["reply"] == "email_result"
    assert any(a in ("search_messages", "list_unread") for a, *_ in calls)
    return calls


def test_unread_then_read_first_uses_cache_no_search(
    app, make_user, connect_account, monkeypatch,
):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    conv = Conversation(user_id=str(user.id)).save()
    calls = _unread_turn(user, app, str(conv.id), monkeypatch)

    calls.clear()
    r2 = collect_service.collect(
        user, app.config, "Which should I read first?",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    assert r2["reply"] == "email_result"
    assert not any(a in ("search_messages", "list_unread") for a, *_ in calls)
    assert "Prakash Mamidi" in r2["message"]
    assert "matching" not in r2["message"].lower()


def test_unread_then_need_reply_analyzes_cache(
    app, make_user, connect_account, monkeypatch,
):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    conv = Conversation(user_id=str(user.id)).save()
    calls = _unread_turn(user, app, str(conv.id), monkeypatch)

    calls.clear()
    r2 = collect_service.collect(
        user, app.config, "Which need a reply?",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    assert r2["reply"] == "email_result"
    assert not any(a in ("search_messages", "list_unread") for a, *_ in calls)
    assert "Prakash Mamidi" in r2["message"]


def test_unread_then_summarize_them_uses_cache(
    app, make_user, connect_account, monkeypatch,
):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    conv = Conversation(user_id=str(user.id)).save()
    calls = _unread_turn(user, app, str(conv.id), monkeypatch)

    calls.clear()
    r2 = collect_service.collect(
        user, app.config, "Summarize them",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    assert r2["reply"] == "email_result"
    assert not any(a in ("search_messages", "list_unread") for a, *_ in calls)
    assert "Prakash Mamidi" in r2["message"] or "email" in r2["message"].lower()


def test_unread_then_search_from_natalie_does_search(
    app, make_user, connect_account, monkeypatch,
):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    conv = Conversation(user_id=str(user.id)).save()
    calls = _mock_unread_then_track(monkeypatch, MIXED, natalie_page=[NATALIE])
    collect_service.collect(
        user, app.config, "what are my unread emails?",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    calls.clear()
    r2 = collect_service.collect(
        user, app.config, "Search emails from Natalie",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    assert any(a == "search_messages" for a, *_ in calls), calls
    # Must not have been swallowed as analytical cache analysis.
    assert email_flow.is_analytical_email_followup("Search emails from Natalie") is False
    assert r2.get("reply") in ("email_result", "email_reply") or r2.get("matched") is True


def test_unread_then_open_second_uses_cache_no_search(
    app, make_user, connect_account, monkeypatch,
):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    monkeypatch.setitem(app.config, "LLM_ASSIST_ENABLED", False)
    conv = Conversation(user_id=str(user.id)).save()
    calls = _unread_turn(user, app, str(conv.id), monkeypatch)

    calls.clear()
    r2 = collect_service.collect(
        user, app.config, "Open the second email",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    assert not any(a in ("search_messages", "list_unread") for a, *_ in calls)
    # Deep-read may call read_message for the remembered second row.
    assert any(a == "read_message" and mid == "m1" for a, _, mid in calls) or (
        r2.get("reply") in ("email_reply", "email_result")
    )
