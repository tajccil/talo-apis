"""Regression cover for three reported email read-path bugs:

Bug 1 — unread/email count was `len()` of a `max_results`-capped listing page
(default 10), so a mailbox with 15 unread reported "10 unread". Fixed by a
dedicated `count_messages` capability reading the Gmail API's own
`resultSizeEstimate` (Outlook: Graph's `@odata.count` via `$count=true`),
which reflects the whole match set regardless of any page-size cap.

Bug 2 — "read the top emails" / "show the top mails" / "read latest emails" /
"show recent emails" collapsed to a single synthesised answer (`reply:
"email_reply"`) instead of listing several messages: `wants_deep_read` fired
on the bare "read" cue, and (when a conversation already had a remembered
email result) `resolve_referenced_email`'s "the email" cue plus the "top"/
"latest" ordinal collapsed the request to "re-read the newest remembered
message". Fixed via `email_flow.is_recent_listing`.

Bug 3 — "how many unread emails", "how many emails do I have", "count unread
emails", "please count how many mails there are" fell through to a live
Gmail search using the literal phrase as query text ("No emails matched
'count how many'") because no count-shaped intent existed. Fixed by routing
these phrases to `gmail_count_messages` ahead of every other mail rule.
"""
from __future__ import annotations

from datetime import datetime

import pytest

from app.automation import collect_service, email_flow
from app.automation import intent_router
from app.integrations.core import scope_registry
from app.integrations.google.gmail_connector import GmailConnector
from app.models.conversation import Conversation

NOW = datetime(2026, 7, 19, 9, 0)  # a Sunday


# --- Bug 3: routing -- count/how-many phrases reach the count tool ---------

@pytest.mark.parametrize("phrase", [
    "How many unread emails are there?",
    "Count unread emails.",
    "How many emails do I have?",
    "Count my emails.",
    "Please count how many mails there are",
])
def test_count_phrases_route_to_count_tool_not_search(phrase):
    cfg = {"KNOWLEDGE_SYNC_ENABLED": False, "LLM_ASSIST_ENABLED": False}
    tool = collect_service._detect_tool(cfg, phrase, now=NOW)
    assert tool == "gmail_count_messages", (phrase, tool)


def test_count_beats_the_bare_unread_listing_rule():
    # "unread" alone still lists; "count unread"/"how many unread" must win.
    routed = intent_router.route("count unread emails")
    assert routed["suggestions"][0]["tool"] == "gmail_count_messages"
    routed = intent_router.route("unread emails")
    assert routed["suggestions"][0]["tool"] == "gmail_list_unread"


@pytest.mark.parametrize("phrase,expected_query", [
    ("How many unread emails are there?", "in:inbox is:unread"),
    ("Count unread emails.", "in:inbox is:unread"),
    ("How many emails do I have?", "in:inbox"),
    ("Count my emails.", "in:inbox"),
    ("Please count how many mails there are", "in:inbox"),
])
def test_count_query_extraction(phrase, expected_query):
    routed = intent_router.route(phrase)
    suggestion = next(s for s in routed["suggestions"] if s["tool"] == "gmail_count_messages")
    assert suggestion["params"]["query"] == expected_query


# --- Bug 1: the reply text and the underlying count are accurate -----------

def test_count_reply_text_phrasing():
    assert email_flow.count_reply_text("is:unread", 15) == "You have 15 unread emails."
    assert email_flow.count_reply_text("is:unread", 1) == "You have 1 unread email."
    assert email_flow.count_reply_text("in:inbox", 47) == "You have 47 emails in your inbox."
    assert email_flow.count_reply_text("", 0) == "You have 0 emails in your inbox."
    # A query with a sender but no "is:unread" gets the generic "matched"
    # phrasing (an is:unread query is always phrased as "unread emails" even
    # when combined with another filter, since that's the dominant signal).
    assert email_flow.count_reply_text('from:"taj"', 3) == '3 emails matched "from:"taj"".'


def test_gmail_connector_count_uses_result_size_estimate_not_len(app, make_user, connect_account):
    """Non-inbox-unread queries still use resultSizeEstimate."""
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))

    calls = []

    class FakeMessages:
        def list(self, userId, q, maxResults):  # noqa: N803 - mirrors googleapiclient's signature
            calls.append({"q": q, "maxResults": maxResults})

            class _Exec:
                def execute(self_inner):
                    return {"resultSizeEstimate": 15, "messages": [{"id": "m1"}]}
            return _Exec()

    class FakeUsers:
        def messages(self):
            return FakeMessages()

        def labels(self):
            raise AssertionError("labels API must not be called for in:inbox counts")

    class FakeService:
        def users(self):
            return FakeUsers()

    conn = GmailConnector(user)
    conn._service = lambda: FakeService()
    result = conn.read_count_messages({"query": "in:inbox"})

    assert result == {"query": "in:inbox", "count": 15}
    assert calls == [{"q": "in:inbox", "maxResults": 1}]


def test_gmail_connector_inbox_unread_count_uses_label_not_estimate(app, make_user, connect_account):
    """Inbox-unread uses labels.threadsUnread — Gmail inbox badge (conversations),
    not messagesUnread (can be higher) or inflated resultSizeEstimate."""
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))

    list_calls = []

    class FakeMessages:
        def list(self, userId, q, maxResults):  # noqa: N803
            list_calls.append({"q": q, "maxResults": maxResults})

            class _Exec:
                def execute(self_inner):
                    # Gmail often over-estimates here (e.g. 201 vs true 110).
                    return {"resultSizeEstimate": 201, "messages": [{"id": "m1"}]}
            return _Exec()

    class FakeLabels:
        def get(self, userId, id):  # noqa: N803, A002
            assert id == "INBOX"

            class _Exec:
                def execute(self_inner):
                    # messagesUnread > threadsUnread when threads have
                    # multiple unread messages — badge uses threadsUnread.
                    return {"messagesUnread": 152, "threadsUnread": 110}
            return _Exec()

    class FakeUsers:
        def messages(self):
            return FakeMessages()

        def labels(self):
            return FakeLabels()

    class FakeService:
        def users(self):
            return FakeUsers()

    conn = GmailConnector(user)
    conn._service = lambda: FakeService()
    result = conn.read_count_messages({"query": "in:inbox is:unread"})

    assert result == {"query": "in:inbox is:unread", "count": 110}
    assert list_calls == []  # never trust the estimate for inbox-unread


def test_end_to_end_count_reports_the_true_total_not_a_capped_list(
    app, make_user, connect_account, monkeypatch,
):
    """Full turn: "how many unread emails" must report the mailbox's real
    count (15) rather than whatever a listing call's max_results (10 by
    default) would have limited a naive len()-based count to."""
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    monkeypatch.setitem(app.config, "KNOWLEDGE_SYNC_ENABLED", False)
    monkeypatch.setitem(app.config, "LLM_ASSIST_ENABLED", False)
    conv = Conversation(user_id=str(user.id)).save()

    def fake_exec(self, action, params):
        assert action == "count_messages"
        assert params.get("query") == "in:inbox is:unread"
        return {"query": "in:inbox is:unread", "count": 15}

    monkeypatch.setattr(GmailConnector, "execute_read_action", fake_exec)

    r = collect_service.collect(
        user, app.config, "How many unread emails are there?",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    assert r["message"] == "You have 15 unread emails."
    assert r["reply"] == "email_count_result"


def test_end_to_end_count_all_emails(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    monkeypatch.setitem(app.config, "KNOWLEDGE_SYNC_ENABLED", False)
    monkeypatch.setitem(app.config, "LLM_ASSIST_ENABLED", False)
    conv = Conversation(user_id=str(user.id)).save()

    def fake_exec(self, action, params):
        assert action == "count_messages"
        assert params.get("query") == "in:inbox"
        return {"query": "in:inbox", "count": 47}

    monkeypatch.setattr(GmailConnector, "execute_read_action", fake_exec)

    r = collect_service.collect(
        user, app.config, "Count my emails.",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    assert r["message"] == "You have 47 emails in your inbox."


# --- Bug 2: "top/latest/recent emails" lists, never a single email_reply ---

@pytest.mark.parametrize("phrase", [
    "Read the top emails",
    "Show the top mails",
    "Read the latest emails",
    "Show recent emails",
])
def test_top_latest_recent_is_not_a_deep_read(phrase):
    assert email_flow.wants_deep_read(phrase) is False


@pytest.mark.parametrize("phrase", [
    "Read the top emails",
    "Show the top mails",
    "Read the latest emails",
    "Show recent emails",
])
def test_top_latest_recent_does_not_resolve_as_a_reference_to_prior_context(phrase):
    # Even with a remembered result from an earlier turn, "the top emails" must
    # be treated as a FRESH listing request, not "re-show me that one email".
    ctx = {"results": [{"message_id": "m1", "subject": "Old one"}]}
    assert email_flow.resolve_referenced_email(phrase, ctx) is None


def test_singular_latest_email_with_a_sender_is_still_a_deep_read():
    # Regression guard: must not over-correct — a genuine single-message
    # request ("Taj's latest EMAIL", singular) keeps working.
    assert email_flow.wants_deep_read("Read Taj's latest email.") is True
    ctx = {"results": [{"message_id": "m1", "subject": "Old one"}]}
    assert email_flow.resolve_referenced_email("open the latest one", ctx)["message_id"] == "m1"


@pytest.mark.parametrize("phrase", [
    "Read the top emails",
    "Show the top mails",
    "Read the latest emails",
    "Show recent emails",
])
def test_top_latest_recent_compiles_to_a_plain_listing_query(phrase):
    from app.automation import gmail_query as gq
    # "top"/"latest"/"recent" must never leak into the query as literal
    # full-text search terms (they're filler, not content) -- else the search
    # looks for the literal word "top" instead of just listing recent mail.
    assert gq.build_gmail_query(phrase, now=NOW) == "in:inbox"


def test_end_to_end_top_emails_lists_never_returns_literal_email_reply(
    app, make_user, connect_account, monkeypatch,
):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    monkeypatch.setitem(app.config, "KNOWLEDGE_SYNC_ENABLED", False)
    monkeypatch.setitem(app.config, "LLM_ASSIST_ENABLED", False)
    conv = Conversation(user_id=str(user.id)).save()

    # Seed prior email context, as a real conversation would have after an
    # earlier "what's in my inbox" turn -- this is exactly the scenario that
    # used to mis-fire the reference-resolution path.
    collect_service._remember_email_context(
        str(conv.id), [{"message_id": "old1", "subject": "Old", "from": "a@b.com", "date": "Mon"}],
    )

    r = collect_service.collect(
        user, app.config, "Read the top emails",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    # A completed search intent handed to the client's normal /execute call --
    # not a synthesised single-email answer.
    assert r.get("reply") != "email_reply"
    assert r.get("tool") == "gmail_search_messages"
    assert r.get("complete") is True
    assert r["payload"]["query"] == "in:inbox"
