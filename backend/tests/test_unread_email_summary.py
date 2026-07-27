"""Unread / mailbox summary-first replies.

Root cause covered here: bare unread asks ("what are my unread mails?") used to
skip the inline ``email_result`` path because ``_is_inline_mail_read`` /
``is_broad_mail_listing`` deliberately exclude the word "unread". They fell
through to /execute + a raw subject dump. Now ``gmail_list_unread`` always
answers inline via ``read_response.summarize_email``, which is summary-first
(actionable highlight + automated de-emphasis + offer full list) unless the
user explicitly asked to list/show all.
"""
from __future__ import annotations

from datetime import datetime

from app.automation import collect_service, llm_extractor, read_response
from app.integrations.core import scope_registry
from app.integrations.google.gmail_connector import GmailConnector
from app.models.conversation import Conversation

NOW = datetime(2026, 7, 19, 9, 0)

_MIXED = [
    {
        "id": "m1", "message_id": "m1",
        "from": "Alice Chen <alice@acme.com>",
        "subject": "Please approve the Q3 budget",
        "date": "2026-07-19",
    },
    {
        "id": "m2", "message_id": "m2",
        "from": "Bob <bob@partner.io>",
        "subject": "Invoice #4421 attached",
        "date": "2026-07-19",
    },
    {
        "id": "m3", "message_id": "m3",
        "from": "GitHub <noreply@github.com>",
        "subject": "[GitHub] Your weekly digest",
        "date": "2026-07-19",
    },
    {
        "id": "m4", "message_id": "m4",
        "from": "LinkedIn <notifications@linkedin.com>",
        "subject": "You have 5 new notifications",
        "date": "2026-07-19",
    },
    {
        "id": "m5", "message_id": "m5",
        "from": "Shop <newsletter@shop.example>",
        "subject": "This week's deals",
        "date": "2026-07-19",
    },
]

_ALL_AUTOMATED = [
    {
        "id": "a1", "message_id": "a1",
        "from": "GitHub <noreply@github.com>",
        "subject": "A dependency update is available",
        "date": "2026-07-19",
    },
    {
        "id": "a2", "message_id": "a2",
        "from": "Slack <noreply@slack.com>",
        "subject": "Unread messages in #general",
        "date": "2026-07-19",
    },
    {
        "id": "a3", "message_id": "a3",
        "from": "News <newsletter@news.example>",
        "subject": "Morning newsletter — July 19",
        "date": "2026-07-19",
    },
]


def _connect_gmail(user, connect_account):
    connect_account(user, scope_registry.scopes_for("gmail"))


def _mock_search(monkeypatch, messages):
    def fake_exec(self, action, params):
        if action in ("search_messages", "list_unread"):
            return {"query": params.get("query") or "is:unread",
                    "count": len(messages), "messages": messages}
        return {"messages": []}
    monkeypatch.setattr(GmailConnector, "execute_read_action", fake_exec)


def _convo(user):
    return Conversation(user_id=str(user.id)).save()


def _disable_llm(monkeypatch, app):
    monkeypatch.setitem(app.config, "KNOWLEDGE_SYNC_ENABLED", False)
    monkeypatch.setitem(app.config, "LLM_ASSIST_ENABLED", False)
    monkeypatch.setattr(llm_extractor, "summarize", lambda *a, **k: None)


# --- Unit: classifier + formatter -------------------------------------------------

def test_wants_explicit_list_phrases():
    assert read_response.wants_explicit_list("list my unread emails")
    assert read_response.wants_explicit_list("show me all unread emails")
    assert read_response.wants_explicit_list("give me the full list")
    assert read_response.wants_explicit_list("show every email")
    assert not read_response.wants_explicit_list("Can you tell me what are my unread mails?")
    assert not read_response.wants_explicit_list("any unread emails?")
    assert not read_response.wants_explicit_list("what's in my inbox")


def test_summary_first_mixed_actionable_and_automated():
    text = read_response.summarize_email(
        {"LLM_ASSIST_ENABLED": False},
        "Can you tell me what are my unread mails?",
        _MIXED,
    )
    low = text.lower()
    assert "5 unread" in low or "5 unread email" in low
    # Actionable highlighted by sender/subject — not buried in a raw dump.
    assert "Alice" in text or "approve" in low
    assert "Invoice" in text or "Bob" in text
    # Automated de-emphasised: mentioned as a group, not every subject listed.
    assert "automated" in low
    assert "Want the full list?" in text
    # Must NOT dump every subject as the primary format.
    assert text.count("•") <= 3
    assert "weekly digest" not in low or "automated" in low


def test_summary_first_all_automated():
    text = read_response.summarize_email(
        {"LLM_ASSIST_ENABLED": False},
        "what are my unread emails?",
        _ALL_AUTOMATED,
    )
    low = text.lower()
    assert "3 unread" in low
    assert "automated" in low
    assert "Want the full list?" in text
    # No per-message subject dump of every notification.
    assert "Morning newsletter" not in text
    assert text.count("•") == 0


def test_explicit_list_still_dumps_subjects():
    text = read_response.summarize_email(
        {"LLM_ASSIST_ENABLED": False},
        "list my unread emails",
        _MIXED,
    )
    low = text.lower()
    assert "5 unread" in low or "you have 5" in low
    assert "•" in text
    assert "approve the q3 budget" in low
    assert "weekly digest" in low
    assert "Want the full list?" not in text  # they already asked for the list


def test_empty_unread_state():
    text = read_response.summarize_email(
        {"LLM_ASSIST_ENABLED": False},
        "any unread emails?",
        [],
    )
    low = text.lower()
    assert "unread" in low and "caught up" in low
    assert "create" not in low


# --- End-to-end: unread ask routes to email_result summary -----------------------

def test_unread_ask_returns_summary_not_raw_subject_dump(
    app, make_user, connect_account, monkeypatch,
):
    user = make_user()
    _connect_gmail(user, connect_account)
    _mock_search(monkeypatch, _MIXED)
    _disable_llm(monkeypatch, app)
    conv = _convo(user)

    r = collect_service.collect(
        user, app.config,
        "Can you tell me what are my unread mails?",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    assert r["reply"] == "email_result"
    assert r["matched"] is False
    msg = r["message"]
    low = msg.lower()
    assert "unread" in low
    assert "automated" in low
    assert "Want the full list?" in msg
    # Hybrid cards still attached.
    assert r["result"]["display"] == "mail_list"
    assert len(r["result"]["messages"]) == 5
    # Not the old frontend-style dump ("You have N emails: subj from X, …").
    assert ", and " not in msg or "automated" in low
    assert msg.count("•") <= 3


def test_explicit_list_unread_end_to_end(
    app, make_user, connect_account, monkeypatch,
):
    user = make_user()
    _connect_gmail(user, connect_account)
    _mock_search(monkeypatch, _MIXED)
    _disable_llm(monkeypatch, app)
    conv = _convo(user)

    r = collect_service.collect(
        user, app.config,
        "list my unread emails",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    assert r["reply"] == "email_result"
    assert "•" in r["message"]
    assert "approve" in r["message"].lower()
    assert "Want the full list?" not in r["message"]


def test_empty_unread_end_to_end(app, make_user, connect_account, monkeypatch):
    user = make_user()
    _connect_gmail(user, connect_account)
    _mock_search(monkeypatch, [])
    _disable_llm(monkeypatch, app)
    conv = _convo(user)

    r = collect_service.collect(
        user, app.config,
        "any unread emails?",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    assert r["reply"] == "email_result"
    assert "caught up" in r["message"].lower()
    assert "result" not in r
