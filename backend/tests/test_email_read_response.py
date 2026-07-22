"""Read-response layer for email: vague/data-seeking mail queries search and get an
answer-first natural summary (with the list kept for cards) instead of falling
through to an off-topic ``context_reply``. Read-only, so empty-states never offer to
create mail.
"""
from datetime import datetime

from app.automation import collect_service, llm_extractor, read_response
from app.integrations.core import scope_registry
from app.integrations.google.gmail_connector import GmailConnector
from app.models.conversation import Conversation

NOW = datetime(2026, 7, 19, 9, 0)

_MSGS = [
    {"message_id": "m1", "from": "ChatGPT", "subject": "Get real help, not just answers", "date": "2026-07-19"},
    {"message_id": "m2", "from": "Microsoft", "subject": "Your single-use code", "date": "2026-07-19"},
]


def _connect_gmail(user, connect_account):
    connect_account(user, scope_registry.scopes_for("gmail"))


def _mock_search(monkeypatch, messages):
    def fake_exec(self, action, params):
        if action == "search_messages":
            return {"query": params.get("query"), "count": len(messages), "messages": messages}
        return {"messages": []}
    monkeypatch.setattr(GmailConnector, "execute_read_action", fake_exec)


def _convo(user):
    return Conversation(user_id=str(user.id)).save()


def test_vague_mail_query_searches_instead_of_context_reply(app, make_user, connect_account, monkeypatch):
    user = make_user()
    _connect_gmail(user, connect_account)
    _mock_search(monkeypatch, _MSGS)
    conv = _convo(user)

    r = collect_service.collect(user, app.config, "anything new?", state={},
                                conversation_id=str(conv.id), now=NOW)
    assert r["reply"] == "email_result"          # not context_reply / offtopic
    assert r["matched"] is False
    assert "2 emails" in r["message"]            # answer-first, from the tool result
    # Hybrid: the structured list is kept so the client can still render cards.
    assert r["result"]["display"] == "mail_list"
    assert len(r["result"]["messages"]) == 2


def test_empty_mailbox_gets_friendly_empty_state_never_create(app, make_user, connect_account, monkeypatch):
    user = make_user()
    _connect_gmail(user, connect_account)
    _mock_search(monkeypatch, [])
    conv = _convo(user)

    r = collect_service.collect(user, app.config, "do I have any mail?", state={},
                                conversation_id=str(conv.id), now=NOW)
    assert r["reply"] == "email_result"
    assert "caught up" in r["message"].lower()
    assert "create" not in r["message"].lower()  # read-only: never offer to create mail
    assert "result" not in r                      # nothing to render


def test_unread_empty_state_wording():
    # "unread" phrasings route to a dedicated tool, so the unread empty-state is
    # exercised at the helper level (kept read-only, mentions unread + caught up).
    msg = read_response.empty_state_email("any unread emails?")
    assert "unread" in msg.lower() and "caught up" in msg.lower()
    assert "create" not in msg.lower()


def test_not_connected_falls_back_no_hijack(app, make_user, monkeypatch):
    # Gmail NOT connected: the fallback must return None and let normal handling run
    # (never an email_result), so the connect/offtopic UX is unchanged.
    user = make_user()
    r = collect_service.collect(user, app.config, "anything new?", state={}, now=NOW)
    assert r.get("reply") != "email_result"


def test_llm_summary_used_when_enabled(app, make_user, connect_account, monkeypatch):
    user = make_user()
    _connect_gmail(user, connect_account)
    _mock_search(monkeypatch, _MSGS)
    conv = _convo(user)
    # The single injectable prose helper — deterministic when patched.
    monkeypatch.setattr(llm_extractor, "summarize",
                        lambda *a, **k: "You have 2 new emails; one is a Microsoft security code.")
    r = collect_service.collect(user, app.config, "anything new?", state={},
                                conversation_id=str(conv.id), now=NOW)
    assert r["message"] == "You have 2 new emails; one is a Microsoft security code."
    assert r["result"]["display"] == "mail_list"   # hybrid still intact


def test_empty_state_helper_is_read_only():
    assert "create" not in read_response.empty_state_email("show my emails").lower()
