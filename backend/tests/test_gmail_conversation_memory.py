"""Conversation memory for email follow-ups -- "open the latest one", "what
are the notes", "summarise the attachment" resolve against the last Gmail
result shown THIS conversation, without re-asking which email is meant (US:
conversation memory). Stored server-side on the Conversation document (see
collect_service._recall_email_context/_remember_email_context) since a
synthesised email answer is a terminal `matched: false` reply the frontend
never round-trips client `state` forward from."""
from __future__ import annotations

from app.automation import collect_service, email_flow
from app.integrations.core import scope_registry
from app.models.conversation import Conversation


# ---------------- unit: resolve_referenced_email ----------------

def test_resolve_referenced_email_with_no_context_returns_none():
    assert email_flow.resolve_referenced_email("open the latest one", None) is None
    assert email_flow.resolve_referenced_email("open the latest one", {"results": []}) is None


def test_resolve_referenced_email_matches_reference_hints():
    ctx = {"results": [{"message_id": "m1", "subject": "A"}, {"message_id": "m2", "subject": "B"}]}
    assert email_flow.resolve_referenced_email("open the latest one", ctx)["message_id"] == "m1"
    assert email_flow.resolve_referenced_email("what are the notes", ctx)["message_id"] == "m1"
    assert email_flow.resolve_referenced_email("summarise the attachment", ctx)["message_id"] == "m1"
    assert email_flow.resolve_referenced_email("open that email", ctx)["message_id"] == "m1"


def test_resolve_referenced_email_ignores_an_unrelated_message():
    ctx = {"results": [{"message_id": "m1", "subject": "A"}]}
    assert email_flow.resolve_referenced_email("what's the weather today", ctx) is None


# ---------------- server-side email_context roundtrip ----------------

def test_remember_and_recall_email_context_roundtrip(app, make_user):
    user = make_user()
    conv = Conversation(user_id=str(user.id)).save()
    assert collect_service._recall_email_context(str(conv.id)) is None

    results = [{"message_id": "m1", "thread_id": "t1", "subject": "Invoice", "from": "a@b.com", "date": "Mon"}]
    collect_service._remember_email_context(str(conv.id), results)
    recalled = collect_service._recall_email_context(str(conv.id))
    # schema_version=2 blob keeps legacy ``results`` for older readers.
    assert recalled["results"] == results
    assert recalled.get("schema_version") == 2
    assert recalled.get("active_result_set", {}).get("source") == "gmail"


def test_remember_email_context_is_a_noop_with_no_results_or_conversation():
    collect_service._remember_email_context(None, [{"message_id": "m1"}])  # no conversation_id -- no-op, no raise
    assert collect_service._recall_email_context(None) is None


# ---------------- full turn: search -> memory -> follow-up ----------------

def _fake_gemini(monkeypatch, module, text):
    class Resp:
        status_code = 200

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": text}]}}]}

    monkeypatch.setattr(module.requests, "post", lambda *a, **k: Resp())


def test_deep_read_search_remembers_context_then_a_bare_followup_resolves_it(
    app, make_user, connect_account, monkeypatch,
):
    from app.automation import email_flow as ef
    from app.integrations.google.gmail_connector import GmailConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    monkeypatch.setitem(app.config, "LLM_ASSIST_ENABLED", True)
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-key")
    # Deterministic keyword routing, not the recall/knowledge-base path, for
    # this test -- see the module-level note in test_gmail_query.py-adjacent
    # tests: "check emails from taj" would otherwise be classified as a
    # knowledge_query recall question when KNOWLEDGE_SYNC_ENABLED is on.
    monkeypatch.setitem(app.config, "KNOWLEDGE_SYNC_ENABLED", False)
    conv = Conversation(user_id=str(user.id)).save()

    search_result = {
        "query": "from:taj",
        "count": 1,
        "messages": [{"id": "m1", "thread_id": "t1", "subject": "Notes", "from": "taj@acme.com", "date": "Mon"}],
    }

    def fake_execute(self, action, params):
        if action == "search_messages":
            return search_result
        assert action == "read_message"
        return {
            "id": "m1", "from": "taj@acme.com", "date": "Mon", "subject": "Notes",
            "body": "Meeting notes: ship by Friday.", "attachments": [],
        }

    monkeypatch.setattr(GmailConnector, "execute_read_action", fake_execute)

    _fake_gemini(monkeypatch, ef, "Ship by Friday, per the meeting notes.")
    r1 = collect_service.collect(
        user, app.config, "check emails from taj", state={}, conversation_id=str(conv.id),
    )
    assert r1["reply"] == "email_reply"
    assert "Friday" in r1["message"]

    conv.reload()
    assert conv.email_context["results"][0]["message_id"] == "m1"

    # Follow-up in the SAME conversation: no sender/search words at all -- must
    # still resolve against the remembered email instead of re-asking "which
    # email?" (the frontend's own `state` never carries this forward, since
    # the first turn's reply was a terminal `matched: false`).
    _fake_gemini(monkeypatch, ef, "The notes say to ship by Friday.")
    r2 = collect_service.collect(
        user, app.config, "what are the notes", state={}, conversation_id=str(conv.id),
    )
    assert r2["reply"] == "email_reply"
    assert "Friday" in r2["message"]


def test_followup_with_no_prior_email_context_falls_through_normally(app, make_user, connect_account):
    """A conversation that never searched an email has nothing to resolve --
    "what are the notes" must fall through to the ordinary (non-email) flow,
    not silently answer about a nonexistent email."""
    user = make_user()
    conv = Conversation(user_id=str(user.id)).save()
    result = collect_service.collect(
        user, app.config, "what are the notes", state={}, conversation_id=str(conv.id),
    )
    assert result.get("reply") != "email_reply"
