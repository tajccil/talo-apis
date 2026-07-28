"""End-to-end Gmail pipeline: intent → slot/query construction → execution →
conversational follow-up.

Covers the failure modes that were reported: a date after "from" being read as a
sender, filters getting dropped when combined, and follow-ups ("open the first
one", "summarise it", "explain the Gemini email") losing the thread because the
list-view search never persisted its result set.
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


# --- query construction: every filter is preserved -------------------------

@pytest.mark.parametrize("text,expected", [
    ("show unread emails from yesterday", ["after:2026/07/18", "before:2026/07/19", "is:unread"]),
    ("emails from July 10", ["after:2026/07/10", "before:2026/07/11"]),
    ("emails from 10 July", ["after:2026/07/10", "before:2026/07/11"]),
    ("emails from 2026-07-10", ["after:2026/07/10", "before:2026/07/11"]),
    ("emails from Monday", ["after:2026/07/13", "before:2026/07/14"]),
    ("emails from last Friday", ["after:2026/07/17", "before:2026/07/18"]),
    ("unread emails from Taj with attachments", ["is:unread", "has:attachment", 'from:"taj"']),
    ("emails from Taj last week", ["newer_than:7d", 'from:"taj"']),
    ("starred emails from Sarah with attachment", ["has:attachment", "is:starred", 'from:"sarah"']),
    ("emails from Taj on July 10", ["after:2026/07/10", "before:2026/07/11", 'from:"taj"']),
    ("unread invoices from Amazon last month", ["newer_than:30d", "is:unread",
                                                '("invoice" OR "bill")', 'from:"amazon"']),
])
def test_query_preserves_every_filter(text, expected):
    q = gq.build_gmail_query(text, now=NOW)
    for part in expected:
        assert part in q, (text, q, "missing:", part)


def test_a_date_after_from_is_never_treated_as_a_sender():
    for phrase in ("emails from July 10", "emails from Monday", "emails from 2026-07-10",
                   "emails from this morning"):
        q = gq.build_gmail_query(phrase, now=NOW).lower()
        assert "from:" not in q, (phrase, q)
    assert gq.extract_sender_hint("emails from July 10") is None
    assert gq.extract_sender_hint("emails from Monday") is None
    assert gq.extract_sender_hint("emails from Taj") == "Taj"
    # A real name that merely starts like a month is still a sender.
    assert gq.extract_sender_hint("emails from Julia") == "Julia"


# --- follow-up resolution: ordinal, semantic, guardrails -------------------

def _ctx():
    return {"results": [
        {"message_id": "m1", "subject": "Your Gemini API invoice", "from": "billing@google.com"},
        {"message_id": "m2", "subject": "Team sync notes", "from": "taj@acme.com"},
        {"message_id": "m3", "subject": "Welcome aboard", "from": "noreply@x.com"},
    ]}


@pytest.mark.parametrize("message,expected", [
    ("open the first one", "m1"),
    ("summarize it", "m1"),
    ("what does it say", "m1"),
    ("open the second one", "m2"),
    ("read the last one", "m3"),
    ("explain the Gemini email", "m1"),
    ("the one from Taj", "m2"),
    ("the invoice email", "m1"),
    ("what does the gemini email say", "m1"),
    ("summarise that email", "m1"),
])
def test_followup_resolves_to_the_right_message(message, expected):
    r = email_flow.resolve_referenced_email(message, _ctx())
    assert r and r["message_id"] == expected, (message, r)


def _unread_list_ctx():
    """Unread-summary style memory: filler subjects that must not steal a
    sender-named follow-up ("work", "important") away from the real from: hit."""
    return {"results": [
        {"message_id": "m_work", "subject": "Team work sync", "from": "billing@acme.com"},
        {"message_id": "m_rizwan", "subject": "TALO documents for review",
         "from": "Sheik Rizwan <rizwan@example.com>"},
        {"message_id": "m_alice", "subject": "Weekly standup notes", "from": "alice@acme.com"},
    ]}


@pytest.mark.parametrize("message", [
    # Phone regression: conversational "sound important" must not compile into
    # is:important and abort memory for an empty "recent from X" search.
    "Those three work emails sound important. Could you open the one from "
    "Sheik Rizwan and give me a quick summary?",
    "open the one from Sheik Rizwan",
    "open the one from Sheik Rizwan and give me a quick summary",
    "summarize the email from Rizwan",
    "summarise the email from Sheik Rizwan",
    "the Rizwan one",
    "the Sheik Rizwan one",
])
def test_open_summarize_from_sender_prefers_remembered_unread(message):
    r = email_flow.resolve_referenced_email(message, _unread_list_ctx())
    assert r and r["message_id"] == "m_rizwan", (message, r)


def test_partial_sender_name_is_case_insensitive():
    ctx = _unread_list_ctx()
    for phrase in ("open the one from rizwan", "the RIZWAN one", "summarize the email from sheik"):
        r = email_flow.resolve_referenced_email(phrase, ctx)
        assert r and r["message_id"] == "m_rizwan", phrase


def test_ambiguous_same_sender_picks_newest_remembered():
    ctx = {"results": [
        {"message_id": "newer", "subject": "A", "from": "Sheik Rizwan <r@x.com>"},
        {"message_id": "older", "subject": "B", "from": "Sheik Rizwan <r@x.com>"},
    ]}
    r = email_flow.resolve_referenced_email("open the one from Rizwan", ctx)
    assert r and r["message_id"] == "newer"


def test_sound_important_is_not_a_new_search_filter():
    """Opinion filler must not trip _carries_new_search_filter via is:important."""
    msg = ("Those three work emails sound important. Could you open the one "
           "from Sheik Rizwan and give me a quick summary?")
    assert "is:important" not in gq.build_gmail_query(msg, now=NOW)
    assert email_flow._carries_new_search_filter(msg) is False


@pytest.mark.parametrize("message", [
    "read my calendar", "open the meeting", "what's the weather today",
    "create an event tomorrow", "the netflix email",  # netflix isn't in the list
])
def test_followup_does_not_hijack_other_intents(message):
    assert email_flow.resolve_referenced_email(message, _ctx()) is None


@pytest.mark.parametrize("message", [
    # A NEW search that carries a hard filter (date range / unread / starred /
    # attachment / label) is NOT a follow-up — even when its sender or keyword
    # coincides with a remembered result. It must route to a fresh Gmail search
    # (e.g. "emails from Taj last week" -> newer_than:7d from:"taj"), not silently
    # re-read the remembered Taj email. Regression: persisting context must not
    # let a later real search get intercepted as a reference.
    "emails from Taj last week",     # newer_than: — Taj is also in the context
    "unread emails from Taj",        # is:unread
    "starred emails from Taj",       # is:starred
    "emails from Taj with attachment",  # has:attachment
    "emails from Taj on July 10",    # after:/before:
    "unread emails",                 # is:unread, no sender at all
])
def test_new_search_with_a_filter_is_not_hijacked_by_email_context(message):
    # Context whose sender/subject deliberately overlaps the queries above.
    ctx = {"results": [
        {"message_id": "m1", "subject": "Team sync notes", "from": "taj@acme.com"},
    ]}
    assert email_flow.resolve_referenced_email(message, ctx) is None


def test_bare_keyword_reference_still_resolves_despite_the_filter_guard():
    # "the invoice email" builds an ("invoice" OR "bill") keyword group — a soft
    # keyword, NOT a hard filter — so it must still resolve as a follow-up.
    ctx = {"results": [
        {"message_id": "m1", "subject": "Your Gemini API invoice", "from": "billing@google.com"},
        {"message_id": "m2", "subject": "Team sync notes", "from": "taj@acme.com"},
    ]}
    r = email_flow.resolve_referenced_email("the invoice email", ctx)
    assert r and r["message_id"] == "m1"


# --- full turn: list search persists context, then a follow-up resolves ----

def _fake_gemini(monkeypatch, text):
    class Resp:
        status_code = 200

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": text}]}}]}

    monkeypatch.setattr(email_flow.requests, "post", lambda *a, **k: Resp())


def _collect(client, headers, message, cid, state=None):
    return client.post("/api/automation/collect",
                       json={"message": message, "state": state, "conversation_id": cid},
                       headers=headers).get_json()


def test_list_search_persists_context_then_followup_reads_it(
    client, app, make_user, auth_headers, connect_account, monkeypatch,
):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    monkeypatch.setitem(app.config, "KNOWLEDGE_SYNC_ENABLED", False)
    monkeypatch.setitem(app.config, "LLM_ASSIST_ENABLED", True)
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-key")
    headers = auth_headers(user)
    conv = Conversation(user_id=str(user.id)).save()
    cid = str(conv.id)

    msgs = [
        {"id": "m1", "thread_id": "t1", "subject": "Your Gemini API invoice",
         "from": "billing@google.com", "date": "Sat"},
        {"id": "m2", "thread_id": "t2", "subject": "Team sync notes", "from": "taj@acme.com", "date": "Fri"},
    ]

    def fake_execute(self, action, params):
        if action == "search_messages":
            return {"query": params.get("query"), "count": len(msgs), "messages": msgs}
        if action == "read_message":
            mid = params["message_id"]
            body = "Amount due: $20 for Gemini API." if mid == "m1" else "Notes: ship Friday."
            return {"id": mid, "from": "billing@google.com", "subject": "Your Gemini API invoice",
                    "date": "Sat", "body": body, "attachments": []}
        raise AssertionError(f"unexpected action {action}")

    monkeypatch.setattr(GmailConnector, "execute_read_action", fake_execute)

    # Turn 1 — a plain LIST search (no deep-read cue), completed then executed.
    r1 = _collect(client, headers, "show unread emails from Taj", cid)
    assert r1["intent"] == "search_emails"
    assert r1["complete"] is True
    ex = client.post("/api/automation/execute", json={
        "tool": r1["tool"], "intent": r1["intent"], "params": r1["payload"],
        "state": r1.get("state"), "conversation_id": cid,
    }, headers=headers).get_json()
    assert ex["result"]["messages"]
    # The list search persisted its result set for follow-ups.
    conv.reload()
    assert conv.email_context["results"][0]["message_id"] == "m1"

    # Turn 2 — "open the first one" resolves from memory and deep-reads it.
    _fake_gemini(monkeypatch, "It's a $20 Gemini API invoice.")
    r2 = _collect(client, headers, "open the first one", cid)
    assert r2["reply"] == "email_reply", r2
    assert "Gemini" in r2["message"] or "invoice" in r2["message"].lower()

    # Turn 3 — a semantic reference ("explain the Gemini email") also resolves.
    _fake_gemini(monkeypatch, "The Gemini invoice is $20, due soon.")
    r3 = _collect(client, headers, "explain the Gemini email", cid)
    assert r3["reply"] == "email_reply", r3


def test_followup_after_search_does_not_fall_into_calendar_or_smalltalk(
    client, app, make_user, auth_headers, connect_account, monkeypatch,
):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    monkeypatch.setitem(app.config, "KNOWLEDGE_SYNC_ENABLED", False)
    monkeypatch.setitem(app.config, "LLM_ASSIST_ENABLED", True)
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-key")
    headers = auth_headers(user)
    conv = Conversation(user_id=str(user.id)).save()
    cid = str(conv.id)
    collect_service._remember_email_context(cid, [
        {"message_id": "m1", "thread_id": "t1", "subject": "Invoice", "from": "a@b.com", "date": "Mon"},
    ])

    def fake_execute(self, action, params):
        assert action == "read_message"
        return {"id": "m1", "from": "a@b.com", "subject": "Invoice", "date": "Mon",
                "body": "Total $10.", "attachments": []}

    monkeypatch.setattr(GmailConnector, "execute_read_action", fake_execute)
    _fake_gemini(monkeypatch, "The invoice totals $10.")

    for followup in ("summarize it", "what does it say"):
        r = _collect(client, headers, followup, cid)
        assert r.get("reply") == "email_reply", (followup, r)


def test_unread_list_then_open_from_sender_deep_reads_remembered_id(
    client, app, make_user, auth_headers, connect_account, monkeypatch,
):
    """Unread listing remembers rows; 'open the one from Rizwan' deep-reads that
    message_id — never an empty recent-from-sender search / no_match_message."""
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    monkeypatch.setitem(app.config, "KNOWLEDGE_SYNC_ENABLED", False)
    monkeypatch.setitem(app.config, "LLM_ASSIST_ENABLED", True)
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-key")
    headers = auth_headers(user)
    conv = Conversation(user_id=str(user.id)).save()
    cid = str(conv.id)

    collect_service._remember_email_context(cid, [
        {"message_id": "m_work", "thread_id": "t0", "subject": "Team work sync",
         "from": "billing@acme.com", "date": "Mon"},
        {"message_id": "m_rizwan", "thread_id": "t1", "subject": "TALO documents",
         "from": "Sheik Rizwan <rizwan@example.com>", "date": "Mon"},
    ])

    read_ids: list[str] = []

    def fake_execute(self, action, params):
        if action == "search_messages":
            # A wrong fallthrough would search and (with empty results) claim
            # "matching senders… none have any recent emails".
            return {"query": params.get("query"), "count": 0, "messages": []}
        assert action == "read_message"
        read_ids.append(params["message_id"])
        return {
            "id": params["message_id"], "from": "Sheik Rizwan <rizwan@example.com>",
            "subject": "TALO documents", "date": "Mon",
            "body": "Please review the TALO docs by Friday.", "attachments": [],
        }

    monkeypatch.setattr(GmailConnector, "execute_read_action", fake_execute)
    _fake_gemini(monkeypatch, "Sheik asks you to review the TALO docs by Friday.")

    followup = (
        "Those three work emails sound important. Could you open the one from "
        "Sheik Rizwan and give me a quick summary?"
    )
    r = _collect(client, headers, followup, cid)
    assert r.get("reply") == "email_reply", r
    assert "recent emails" not in (r.get("message") or "").lower()
    assert "matching senders" not in (r.get("message") or "").lower()
    assert read_ids == ["m_rizwan"]
    assert "TALO" in r["message"] or "Friday" in r["message"]


def _urgent_unread_ctx():
    """Phone regression shape: GCP verification + AWS maintenance highlighted
    as urgent; GCP is newest (results[0])."""
    return {"results": [
        {"message_id": "m_gcp", "thread_id": "t_gcp",
         "subject": "[Action required] More information is needed to verify your account",
         "from": "Google Cloud Platform <CloudPlatform-noreply@google.com>",
         "date": "Mon"},
        {"message_id": "m_aws", "thread_id": "t_aws",
         "subject": "Fwd: [Action may be Required] Amazon EC2 Maintenance",
         "from": "Prakash ME <prakash.mamidi@cortexcraft.com>",
         "date": "Mon"},
        {"message_id": "m_other", "thread_id": "t3",
         "subject": "Post App Go Live tidy up", "from": "dbdaveg <dbdaveg@gmail.com>",
         "date": "Sun"},
    ]}


@pytest.mark.parametrize("message", [
    "open the Google Cloud verification email",
    "summarize the Google Cloud verification email",
    "open that Google Cloud verification email",
    "Could you summarize the Google Cloud email as well?",
    # Narrative names the already-explained AWS item AND asks for the other —
    # "the AWS one" must not steal resolve from the Google Cloud ask.
    "You previously said there were two urgent emails: the Google Cloud "
    "verification email and the AWS maintenance email. You explained the AWS "
    "one, but you didn't explain why the Google Cloud email is urgent. Could "
    "you summarize that one as well?",
    "open that email instead of saying it isn't available",
    "Could you open that email instead of saying it isn't available?",
    "open that one",
    "summarize that one as well",
])
def test_google_cloud_verification_resolves_from_urgent_unread_list(message):
    r = email_flow.resolve_referenced_email(message, _urgent_unread_ctx())
    assert r and r["message_id"] == "m_gcp", (message, r)


def test_aws_summarize_still_resolves_when_inspect_clause_names_it():
    msg = ("Could you briefly explain why those two are urgent, and after that, "
           "summarize the AWS maintenance email from Prakash ME?")
    r = email_flow.resolve_referenced_email(msg, _urgent_unread_ctx())
    assert r and r["message_id"] == "m_aws", r


def test_unread_then_open_google_cloud_verification_reads_by_id(
    client, app, make_user, auth_headers, connect_account, monkeypatch,
):
    """Unread list caches GCP row; descriptive open deep-reads that message_id
    — never claims 'not available' / 'no access' or falls into a fresh search."""
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    monkeypatch.setitem(app.config, "KNOWLEDGE_SYNC_ENABLED", False)
    monkeypatch.setitem(app.config, "LLM_ASSIST_ENABLED", True)
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-key")
    headers = auth_headers(user)
    conv = Conversation(user_id=str(user.id)).save()
    cid = str(conv.id)

    collect_service._remember_email_context(cid, _urgent_unread_ctx()["results"])

    read_ids: list[str] = []

    def fake_execute(self, action, params):
        if action == "search_messages":
            return {"query": params.get("query"), "count": 0, "messages": []}
        assert action == "read_message"
        read_ids.append(params["message_id"])
        return {
            "id": params["message_id"],
            "from": "Google Cloud Platform <CloudPlatform-noreply@google.com>",
            "subject": "[Action required] More information is needed to verify your account",
            "date": "Mon",
            "body": "Please verify your Google Cloud account by submitting more info.",
            "attachments": [],
        }

    monkeypatch.setattr(GmailConnector, "execute_read_action", fake_execute)
    _fake_gemini(monkeypatch, "Google Cloud needs more information to verify the account.")

    for followup in (
        "open the Google Cloud verification email",
        "You explained the AWS one. Could you summarize that Google Cloud "
        "verification email as well?",
        "Could you open that email instead of saying it isn't available?",
    ):
        read_ids.clear()
        r = _collect(client, headers, followup, cid)
        assert r.get("reply") == "email_reply", (followup, r)
        low = (r.get("message") or "").lower()
        assert "not available" not in low and "don't have access" not in low
        assert "do not have access" not in low
        assert "matching senders" not in low
        assert read_ids == ["m_gcp"], (followup, read_ids)
