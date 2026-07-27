"""Summary-first unread-email responses: "what are my unread mails?" answers
with the total count, actionable mail bulleted, automated mail (LinkedIn,
DMARC, newsletters, no-reply) grouped to one line with counts, and the full
itemised list only on explicit request. Empty mailbox says so; all-automated
says nothing needs action.
"""
from datetime import datetime

from app.automation import collect_service, gmail_query, read_response
from app.integrations.core import scope_registry
from app.integrations.google.gmail_connector import GmailConnector
from app.models.conversation import Conversation

NOW = datetime(2026, 7, 19, 9, 0)
CFG: dict = {}  # LLM disabled -> deterministic summary path

PERSONAL = {"from": "Prakash Mamidi <prakashmamidi@cortexcraft.com>",
            "subject": "HR Portal BRD review needed", "date": "2026-07-19"}
LINKEDIN_1 = {"from": "LinkedIn <notifications-noreply@linkedin.com>",
              "subject": "You appeared in 9 searches", "date": "2026-07-19"}
LINKEDIN_2 = {"from": "LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>",
              "subject": "New jobs for you", "date": "2026-07-18"}
DMARC = {"from": "dmarcreport@microsoft.com",
         "subject": "Dmarc Aggregate Report Domain: cortexcraft.com", "date": "2026-07-18"}
NEWSLETTER = {"from": "TLDR <dan@tldrnewsletter.com>",
              "subject": "TLDR Newsletter: AI roundup", "date": "2026-07-18"}
OTP = {"from": "Microsoft account team <no-reply@accountprotection.microsoft.com>",
       "subject": "Your single-use verification code", "date": "2026-07-19"}

MIXED = [PERSONAL, LINKEDIN_1, LINKEDIN_2, DMARC, NEWSLETTER]
ALL_AUTOMATED = [LINKEDIN_1, LINKEDIN_2, DMARC, NEWSLETTER]


# --- deterministic summary shape ---------------------------------------------

def test_mixed_unread_gets_summary_not_raw_list():
    # No total → "at least N" from the page (page size is not the mailbox).
    msg = read_response.summarize_email(CFG, "what are my unread mails?", MIXED)
    assert msg.startswith("You have at least 5 unread emails.")
    # Actionable (personal) mail is bulleted; automated mail is NOT.
    assert "• Prakash Mamidi" in msg
    assert "• LinkedIn" not in msg and "You appeared in 9 searches" not in msg
    # Automated mail is grouped with counts, and the full list is offered.
    assert "2 LinkedIn notifications" in msg
    assert "1 DMARC report" in msg
    assert "1 newsletter" in msg
    assert "full list" in msg.lower()


def test_all_automated_says_nothing_needs_action():
    msg = read_response.summarize_email(CFG, "any unread emails?", ALL_AUTOMATED)
    assert msg.startswith("You have at least 4 unread emails.")
    assert "needs action" in msg
    assert "•" not in msg  # nothing itemised
    assert "2 LinkedIn notifications" in msg and "1 DMARC report" in msg


def test_explicit_list_request_gets_itemised_list():
    msg = read_response.summarize_email(CFG, "list my unread emails", MIXED)
    # Every message bulleted, including the automated ones — no grouping.
    for m in MIXED:
        assert m["subject"] in msg
    assert "LinkedIn notification" not in msg


def test_empty_unread_says_caught_up():
    msg = read_response.summarize_email(CFG, "what are my unread mails?", [])
    assert "unread" in msg.lower() and "caught up" in msg.lower()


def test_true_total_wins_over_page_length():
    msg = read_response.summarize_email(CFG, "unread emails?", MIXED, total=15)
    assert msg.startswith("You have 15 unread emails.")


def test_page_of_ten_with_total_116_leads_with_116():
    """Regression: listing page is max_results=10; badge total is threadsUnread."""
    page = [{"from": f"Sender {i} <s{i}@ex.com>", "subject": f"Subj {i}",
             "date": "2026-07-19"} for i in range(10)]
    msg = read_response.summarize_email(
        CFG, "can you tell me what are my unread emails are", page, total=116,
    )
    assert msg.startswith("You have 116 unread emails.")
    assert not msg.split("\n", 1)[0].startswith("You have 10 ")


def test_missing_total_says_at_least_page_size():
    page = [{"from": f"s{i}", "subject": f"t{i}"} for i in range(10)]
    msg = read_response.summarize_email(CFG, "unread emails?", page, total=None)
    assert msg.startswith("You have at least 10 unread emails.")


def test_llm_invented_page_count_is_rewritten(monkeypatch):
    """LLM often echoes len(JSON) as '10'; we force the authoritative lead."""
    page = [{"from": f"s{i}", "subject": f"t{i}"} for i in range(10)]
    monkeypatch.setattr(
        "app.automation.llm_extractor.summarize",
        lambda *a, **k: (
            "You have 10 unread emails.\n\n"
            "Worth a look:\n• s0 — t0\n\nWant the full list?"
        ),
    )
    msg = read_response.summarize_unread_email(
        CFG, "what are my unread emails?", page, total=116,
    )
    assert msg.startswith("You have 116 unread emails.")
    assert "• s0 — t0" in msg
    assert "You have 10 unread" not in msg


def test_otp_from_automated_sender_still_highlighted():
    msg = read_response.summarize_email(CFG, "unread mails", [LINKEDIN_1, OTP])
    assert "• Microsoft account team" in msg
    assert "1 LinkedIn notification" in msg


# --- routing: broad unread listings answer inline ----------------------------

def test_broad_unread_listing_detection():
    for q in ("Can you tell me what are my unread mails?", "what are my unread emails",
              "do I have any unread messages?", "unread emails",
              "emails I haven't read yet"):
        assert gmail_query.is_broad_unread_listing(q) is True, q
    for q in ("unread emails from Taj", "unread from yesterday",
              "unread invoices", "what are my mails", "anything new?"):
        assert gmail_query.is_broad_unread_listing(q) is False, q


_ATTENTION_PHRASES = (
    "That's much better. Thanks. Could you also tell me if there are any "
    "emails that need my immediate attention or a reply today?",
    "do any of my unread emails need attention today",
    "need attention today",
    "emails that need my immediate attention",
    "which unread emails require a response",
    "look through my unread emails and tell me which ones need a reply",
    "Could you look through my unread emails and tell me which ones, if any, "
    "are important or require a response?",
)


def test_attention_ask_detection():
    for q in _ATTENTION_PHRASES:
        assert gmail_query.is_attention_ask(q) is True, q
    # Bare Gmail "important" flag — not attention analysis.
    assert gmail_query.is_attention_ask("any important email") is False


def test_attention_ask_compiles_to_inbox_unread_not_keyword_search():
    """Never leak conversational filler / 'today' / 'important' into a search."""
    for q in _ATTENTION_PHRASES:
        if not gmail_query.is_unread_attention_ask(q):
            continue  # bare "need attention today" needs mail context, not a query
        assert gmail_query.build_gmail_query(q, NOW) == "in:inbox is:unread", q
        assert gmail_query.has_filters_beyond_unread(q) is False, q
        built = gmail_query.build_gmail_query(q, NOW)
        assert "matching" not in built and "attention" not in built
        assert "thanks" not in built and "better" not in built
    # Exact failing phone phrase.
    exact = (
        "That's much better. Thanks. Could you also tell me if there are any "
        "emails that need my immediate attention or a reply today?"
    )
    assert gmail_query.build_gmail_query(exact, NOW) == "in:inbox is:unread"
    assert gmail_query.is_broad_unread_listing(exact) is True
    assert collect_service._is_inline_mail_read(exact) is True
    # Bare important flag is unchanged.
    assert gmail_query.build_gmail_query("any important email", NOW) == "is:important"

def test_attention_ask_empty_state_is_unread_not_matching():
    msg = read_response.empty_state_email(
        "emails that need my immediate attention or a reply today"
    )
    assert "caught up" in msg.lower()
    assert "matching" not in msg.lower()


def test_attention_ask_uses_unread_summary_shape():
    msg = read_response.summarize_email(
        CFG,
        "Could you also tell me if there are any emails that need my "
        "immediate attention or a reply today?",
        MIXED,
        total=5,
    )
    assert msg.startswith("You have 5 unread emails.")
    assert "• Prakash Mamidi" in msg
    assert "matching" not in msg.lower()


def test_inline_mail_read_now_covers_unread():
    assert collect_service._is_inline_mail_read("Can you tell me what are my unread mails?")
    assert not collect_service._is_inline_mail_read("unread emails from Taj")
    assert collect_service._is_inline_mail_read(
        "emails that need my immediate attention or a reply today"
    )

# --- end-to-end: collect answers unread asks with the summary ----------------

def _mock_gmail(monkeypatch, messages, total=None):
    def fake_exec(self, action, params):
        if action in ("search_messages", "list_unread"):
            return {"query": params.get("query"), "count": len(messages),
                    "messages": messages}
        if action == "count_messages":
            return {"query": params.get("query"), "count": total or len(messages)}
        return {"messages": []}
    monkeypatch.setattr(GmailConnector, "execute_read_action", fake_exec)

def test_broad_unread_compiles_to_inbox_unread():
    for q in ("what are my unread mails?", "unread emails", "show unread mail"):
        assert gmail_query.build_gmail_query(q) == "in:inbox is:unread", q


def test_collect_answers_unread_with_exact_label_count(
    app, make_user, connect_account, monkeypatch,
):
    """Summary uses inbox threadsUnread badge count (110), not messagesUnread/estimate."""
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    conv = Conversation(user_id=str(user.id)).save()

    def fake_exec(self, action, params):
        if action in ("search_messages", "list_unread"):
            assert params.get("query") == "in:inbox is:unread"
            return {"query": "in:inbox is:unread", "count": len(MIXED), "messages": MIXED}
        if action == "count_messages":
            assert params.get("query") == "in:inbox is:unread"
            return {"query": "in:inbox is:unread", "count": 110}
        return {"messages": []}

    monkeypatch.setattr(GmailConnector, "execute_read_action", fake_exec)

    r = collect_service.collect(
        user, app.config, "what are my unread mails?",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    assert r["message"].startswith("You have 110 unread emails.")
    assert r["result"]["count"] == 110


def test_collect_answers_unread_ask_with_summary(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    _mock_gmail(monkeypatch, MIXED)
    conv = Conversation(user_id=str(user.id)).save()

    r = collect_service.collect(user, app.config, "Can you tell me what are my unread mails?",
                                state={}, conversation_id=str(conv.id), now=NOW)
    assert r["reply"] == "email_result"          # answered inline, not a raw /execute payload
    assert r["message"].startswith("You have 5 unread emails.")
    assert "2 LinkedIn notifications" in r["message"]
    # Hybrid: the structured list is kept so the client can still render cards.
    assert r["result"]["display"] == "mail_list"
    assert len(r["result"]["messages"]) == 5


def test_collect_unread_empty_state(app, make_user, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    _mock_gmail(monkeypatch, [])
    conv = Conversation(user_id=str(user.id)).save()

    r = collect_service.collect(user, app.config, "what are my unread emails?",
                                state={}, conversation_id=str(conv.id), now=NOW)
    assert r["reply"] == "email_result"
    assert "caught up" in r["message"].lower()


def test_collect_attention_ask_answers_unread_summary_not_matching(
    app, make_user, connect_account, monkeypatch,
):
    """Exact phone failure: follow-up attention ask must not invent a keyword
    search that returns empty 'matching emails'."""
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    _mock_gmail(monkeypatch, MIXED, total=5)
    conv = Conversation(user_id=str(user.id)).save()
    phrase = (
        "That's much better. Thanks. Could you also tell me if there are any "
        "emails that need my immediate attention or a reply today?"
    )
    r = collect_service.collect(
        user, app.config, phrase, state={}, conversation_id=str(conv.id), now=NOW,
    )
    assert r["reply"] == "email_result"
    assert "matching" not in r["message"].lower()
    assert r["message"].startswith("You have 5 unread emails.")
    assert "• Prakash Mamidi" in r["message"]


def test_attention_followup_uses_remembered_unread_set(
    app, make_user, connect_account, monkeypatch,
):
    """After an unread turn, attention/reply follow-up analyses memory — no
    re-search that could invent empty matching results."""
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    search_calls = []

    def fake_exec(self, action, params):
        search_calls.append((action, params.get("query")))
        if action in ("search_messages", "list_unread"):
            return {"query": params.get("query"), "count": len(MIXED),
                    "messages": [{**m, "id": f"m{i}", "thread_id": f"t{i}"}
                                 for i, m in enumerate(MIXED)]}
        if action == "count_messages":
            return {"query": params.get("query"), "count": len(MIXED)}
        return {"messages": []}

    monkeypatch.setattr(GmailConnector, "execute_read_action", fake_exec)
    conv = Conversation(user_id=str(user.id)).save()

    r1 = collect_service.collect(
        user, app.config, "what are my unread mails?",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    assert r1["reply"] == "email_result"
    assert search_calls  # first turn fetched

    search_calls.clear()
    r2 = collect_service.collect(
        user, app.config,
        "Could you also tell me if there are any emails that need my "
        "immediate attention or a reply today?",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    assert r2["reply"] == "email_result"
    assert search_calls == []  # analysed remembered set; no re-search
    assert "matching" not in r2["message"].lower()
    assert "• Prakash Mamidi" in r2["message"]
    assert r2["message"].startswith("You have")
