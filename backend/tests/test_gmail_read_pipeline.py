"""Natural-language Gmail READ requests: route → clean query → execute → answer.

Regression cover for the bug where queries like "read the emails I got today and
tell me what's in them" or "what emails did I receive yesterday?" either fell
back to a generic assistant reply (no Gmail tool routed) or executed with a
junk-polluted query ("after:… tell them") that a real Gmail search zeroes out.

Tests assert on the QUERY STRING (where the bug lives) and capture the connector's
*search* query end-to-end — a mock that returns canned results regardless of
query would hide the primary failure.
"""
from __future__ import annotations

from datetime import datetime

import pytest

from app.automation import collect_service, email_flow
from app.automation import gmail_query as gq
from app.integrations.core import scope_registry
from app.integrations.google.gmail_connector import GmailConnector
from app.models.conversation import Conversation

NOW = datetime(2026, 7, 19, 9, 0)  # a Sunday


# --- query construction: natural phrasing -> a CLEAN Gmail query -------------

@pytest.mark.parametrize("phrase,expected", [
    ("Read today's emails.", "after:2026/07/19 before:2026/07/20"),
    ("Show today's unread emails.", "after:2026/07/19 before:2026/07/20 is:unread"),
    ("What emails did I receive yesterday?", "after:2026/07/18 before:2026/07/19"),
    ("Can you read the emails I got today and tell me what is in them?",
     "after:2026/07/19 before:2026/07/20"),
    ("What emails did I miss today?", "after:2026/07/19 before:2026/07/20"),
    ("Read Taj's latest email.", 'from:"taj"'),
    ("Show unread emails from Gemini.", 'is:unread from:"gemini"'),
    ("Explain the body of the email from Gemini.", 'from:"gemini"'),
    ("Read the latest email from Taj and summarize it.", 'from:"taj"'),
    ("Tell me what Gemini sent yesterday.", 'after:2026/07/18 before:2026/07/19 from:"gemini"'),
    ("Show Taj's unread email", 'is:unread from:"taj"'),
    ("Show emails received on July 10.", "after:2026/07/10 before:2026/07/11"),
])
def test_natural_query_builds_a_clean_gmail_query(phrase, expected):
    assert gq.build_gmail_query(phrase, now=NOW) == expected


def test_no_conversational_junk_leaks_as_search_terms():
    for phrase in ("Can you read the emails I got today and tell me what is in them?",
                   "Read the latest email from Taj and summarize it.",
                   "Explain the body of the email from Gemini."):
        q = gq.build_gmail_query(phrase, now=NOW)
        for junk in ("tell", "them", "summarize", "summarise", "body", "latest", "explain", "it"):
            assert junk not in q, (phrase, q, junk)


def test_sent_folder_only_for_own_sent_not_a_send_verb():
    # "sent" as a FOLDER stays in:sent; "<name> sent" is mail FROM that person.
    assert gq.build_gmail_query("show me my sent emails", now=NOW) == "in:sent"
    assert "in:sent" not in gq.build_gmail_query("what did Gemini send yesterday", now=NOW)


def test_possessive_sender_is_not_a_date_word():
    # "Today's"/"Yesterday's" at a sentence start must NOT become a sender.
    assert gq.build_gmail_query("Today's emails", now=NOW) == "after:2026/07/19 before:2026/07/20"
    assert gq.build_gmail_query("Yesterday's unread mail", now=NOW) == \
        "after:2026/07/18 before:2026/07/19 is:unread"


# --- routing: natural phrasing reaches a Gmail READ tool --------------------

@pytest.mark.parametrize("phrase", [
    "What emails did I receive yesterday?",
    "Can you read the emails I got today and tell me what is in them?",
    "What emails did I miss today?",
    "Read Taj's latest email.",
    "Show unread emails from Gemini.",
    "Explain the body of the email from Gemini.",
])
def test_natural_read_routes_to_a_gmail_tool(phrase):
    tool = collect_service._detect_tool({"KNOWLEDGE_SYNC_ENABLED": False}, phrase, now=NOW)
    assert tool in ("gmail_search_messages", "gmail_list_unread"), (phrase, tool)


def test_unread_with_a_sender_is_promoted_to_full_search():
    cfg = {"KNOWLEDGE_SYNC_ENABLED": False}
    # A plain "show unread" stays the dedicated lister; adding a sender/date
    # promotes it to a full search so the filter actually survives.
    assert collect_service._detect_tool(cfg, "show unread", now=NOW) == "gmail_list_unread"
    assert collect_service._detect_tool(cfg, "Show Taj's unread email", now=NOW) == "gmail_search_messages"


# --- end-to-end: executes Gmail with a CLEAN query, answers with content -----

def _fake_gemini(monkeypatch, text):
    class R:
        status_code = 200

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": text}]}}]}

    monkeypatch.setattr(email_flow.requests, "post", lambda *a, **k: R())


def test_read_todays_emails_executes_gmail_with_a_clean_query(
    app, make_user, connect_account, monkeypatch,
):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    monkeypatch.setitem(app.config, "KNOWLEDGE_SYNC_ENABLED", False)
    monkeypatch.setitem(app.config, "LLM_ASSIST_ENABLED", True)
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "k")
    conv = Conversation(user_id=str(user.id)).save()

    search_queries: list = []
    msgs = [{"id": "m1", "thread_id": "t1", "subject": "Meeting Notes",
             "from": "gemini@google.com", "date": "Today", "body": "Design approval needed."}]

    def fake_exec(self, action, params):
        if action == "search_messages":
            search_queries.append(params.get("query"))
            return {"query": params.get("query"), "count": len(msgs), "messages": msgs}
        return {"id": "m1", "from": "gemini@google.com", "subject": "Meeting Notes",
                "date": "Today", "body": "Design approval needed.", "attachments": []}

    monkeypatch.setattr(GmailConnector, "execute_read_action", fake_exec)
    _fake_gemini(monkeypatch, "Gemini shared the meeting notes and asked for design approval.")

    r = collect_service.collect(
        user, app.config, "Can you read the emails I got today and tell me what is in them?",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    # Gmail actually ran, with a CLEAN date-only query (no "tell them" junk).
    assert search_queries == ["after:2026/07/19 before:2026/07/20"], search_queries
    # And the user gets a content answer, not a generic/context fallback.
    assert r["reply"] == "email_reply", r
    assert "approval" in r["message"].lower() or "notes" in r["message"].lower()


def test_receive_yesterday_executes_gmail_not_generic_fallback(
    app, make_user, connect_account, monkeypatch,
):
    """Each in its OWN fresh conversation (no prior email context) — the true
    routing baseline the bug is about."""
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    monkeypatch.setitem(app.config, "KNOWLEDGE_SYNC_ENABLED", False)
    monkeypatch.setitem(app.config, "LLM_ASSIST_ENABLED", False)  # deterministic
    conv = Conversation(user_id=str(user.id)).save()

    search_queries: list = []

    def fake_exec(self, action, params):
        search_queries.append((action, params.get("query")))
        return {"query": params.get("query"), "count": 0, "messages": []}

    monkeypatch.setattr(GmailConnector, "execute_read_action", fake_exec)

    r = collect_service.collect(
        user, app.config, "What emails did I receive yesterday?",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    # It routed to Gmail (a completed search intent for /execute), NOT smalltalk.
    assert r.get("tool") == "gmail_search_messages", r
    assert r.get("complete") is True
    assert r["payload"]["query"] == "after:2026/07/18 before:2026/07/19"
