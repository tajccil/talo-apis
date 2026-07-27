"""Conversation-stateful analytical email follow-ups.

After an unread/list turn caches activeEmailResults, questions like
"Which should I read first?" / "Which need a reply?" / "Summarize them"
must analyse that cache — never invent a Gmail keyword search from
conversational filler. New retrieval criteria still search.

Also covers selection, inspection, refinement, correction, pagination
honesty, empty-filter vocabulary, and calendar misrouting guards.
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
        "which emails matter today?",
        "Which emails matter today?",
        "how urgent are these?",
        "which are urgent?",
        "categorize them",
        "group them by type",
        "give me a short summary",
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


def test_correction_and_refinement_detectors():
    assert email_flow.is_email_list_correction("I meant the emails") is True
    assert email_flow.is_email_list_correction("use the list you showed") is True
    assert email_flow.is_email_list_correction("the emails you listed") is True
    assert email_flow.is_email_list_correction("Search emails from Natalie") is False
    assert email_flow.is_email_cache_refinement("Only show human senders") is True
    assert email_flow.is_email_cache_refinement("Ignore CI notifications") is True
    assert email_flow.is_show_more_emails("show more") is True
    assert email_flow.is_show_more_emails("show more emails") is True


def test_analyze_cached_prioritizes_personal():
    msg = read_response.analyze_cached_emails(
        CFG, "Which ones should I deal with first?", MIXED,
    )
    assert "Prakash Mamidi" in msg
    assert "HR Portal BRD" in msg
    # Automated LinkedIn is not bulleted as top priority.
    assert "You appeared in 9 searches" not in msg


def test_analyze_cached_categorizes():
    msg = read_response.analyze_cached_emails(CFG, "categorize them", MIXED)
    assert "Work / personal" in msg
    assert "Prakash Mamidi" in msg
    assert "Automated" in msg or "LinkedIn" in msg


def test_analyze_cached_pagination_honesty():
    msg = read_response.analyze_cached_emails(
        CFG, "which emails matter today?", MIXED, total=132,
    )
    assert "3 emails currently displayed" in msg or "of 132" in msg
    assert "subject" in msg.lower()
    assert "Prakash Mamidi" in msg


def test_empty_filter_miss_vs_search_miss():
    assert "displayed" in read_response.empty_filter_miss(8, "newsletters").lower()
    assert "matching your request" in read_response.empty_state_email("find invoices").lower()
    assert "displayed" not in read_response.empty_state_email("find invoices").lower()


def test_descriptive_selection_hr_one():
    ctx = {"results": [
        {"message_id": "m0", "from": PERSONAL["from"], "subject": PERSONAL["subject"]},
        {"message_id": "m1", "from": LINKEDIN["from"], "subject": LINKEDIN["subject"]},
        {"message_id": "m2", "from": NATALIE["from"], "subject": NATALIE["subject"]},
    ]}
    hit = email_flow.resolve_referenced_email("the HR one", ctx)
    assert hit and hit["message_id"] == "m0"


def test_filter_cached_human_senders():
    rows, desc = email_flow.filter_cached_emails("Only show human senders", MIXED)
    assert desc == "from human senders"
    assert len(rows) == 2
    assert all("LinkedIn" not in (r.get("from") or "") for r in rows)


def _mock_unread_then_track(monkeypatch, page, *, natalie_page=None, total=None):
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
            return {"query": params.get("query"),
                    "count": total if total is not None else len(page)}
        if action == "read_message":
            mid = params.get("message_id")
            for i, m in enumerate(page):
                if f"m{i}" == mid:
                    return {**m, "id": mid, "body": "Body text about the BRD.", "attachments": []}
            return {"id": mid, "from": "x", "subject": "y", "body": "", "attachments": []}
        return {"messages": []}

    monkeypatch.setattr(GmailConnector, "execute_read_action", fake_exec)
    return calls


def _unread_turn(user, app, conv_id, monkeypatch, page=MIXED, *, total=None):
    calls = _mock_unread_then_track(monkeypatch, page, total=total)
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


def test_unread_then_matter_today_uses_cache_not_calendar(
    app, make_user, connect_account, monkeypatch,
):
    """Misrouting guard: email 'matter today' must not hit Calendar or junk search."""
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    conv = Conversation(user_id=str(user.id)).save()
    calls = _unread_turn(user, app, str(conv.id), monkeypatch)

    calls.clear()
    r2 = collect_service.collect(
        user, app.config, "which emails matter today?",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    assert r2["reply"] == "email_result"
    assert r2.get("reply") != "calendar_read"
    assert not any(a in ("search_messages", "list_unread") for a, *_ in calls)
    # Must not have searched Gmail for the literal word "matter".
    assert not any(q and "matter" in q.lower() for _, q, _ in calls)
    assert "Prakash Mamidi" in r2["message"]
    assert "matching" not in r2["message"].lower()


def test_unread_then_categorize_uses_cache(
    app, make_user, connect_account, monkeypatch,
):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    conv = Conversation(user_id=str(user.id)).save()
    calls = _unread_turn(user, app, str(conv.id), monkeypatch)
    calls.clear()
    r2 = collect_service.collect(
        user, app.config, "categorize them",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    assert not any(a in ("search_messages", "list_unread") for a, *_ in calls)
    assert "Prakash Mamidi" in r2["message"]


def test_unread_then_emails_you_listed_is_correction_not_search(
    app, make_user, connect_account, monkeypatch,
):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    conv = Conversation(user_id=str(user.id)).save()
    calls = _unread_turn(user, app, str(conv.id), monkeypatch)
    calls.clear()
    r2 = collect_service.collect(
        user, app.config, "the emails you listed",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    assert r2["reply"] == "email_result"
    assert not any(a in ("search_messages", "list_unread") for a, *_ in calls)
    assert "listed" not in (calls[0][1] or "").lower() if calls else True


def test_unread_then_meant_the_emails_restores_list(
    app, make_user, connect_account, monkeypatch,
):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    conv = Conversation(user_id=str(user.id)).save()
    calls = _unread_turn(user, app, str(conv.id), monkeypatch)
    calls.clear()
    r2 = collect_service.collect(
        user, app.config, "No, I meant the emails",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    assert r2["reply"] == "email_result"
    assert not any(a in ("search_messages", "list_unread") for a, *_ in calls)


def test_unread_then_only_human_senders_filters_in_memory(
    app, make_user, connect_account, monkeypatch,
):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    conv = Conversation(user_id=str(user.id)).save()
    calls = _unread_turn(user, app, str(conv.id), monkeypatch)
    calls.clear()
    r2 = collect_service.collect(
        user, app.config, "Only show human senders",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    assert not any(a in ("search_messages", "list_unread") for a, *_ in calls)
    assert "Prakash Mamidi" in r2["message"]
    assert "Natalie" in r2["message"]
    assert "You appeared in 9 searches" not in r2["message"]


def test_unread_then_show_more_pagination_honesty(
    app, make_user, connect_account, monkeypatch,
):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    conv = Conversation(user_id=str(user.id)).save()
    calls = _unread_turn(user, app, str(conv.id), monkeypatch, total=132)
    calls.clear()
    r2 = collect_service.collect(
        user, app.config, "show more",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    assert not any(a in ("search_messages", "list_unread") for a, *_ in calls)
    assert "132" in r2["message"] or "page" in r2["message"].lower()
    assert "3" in r2["message"]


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


def test_unread_then_open_natalie_by_sender_uses_message_id(
    app, make_user, connect_account, monkeypatch,
):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    monkeypatch.setitem(app.config, "LLM_ASSIST_ENABLED", False)
    conv = Conversation(user_id=str(user.id)).save()
    calls = _unread_turn(user, app, str(conv.id), monkeypatch)
    calls.clear()
    r2 = collect_service.collect(
        user, app.config, "Open the one from Natalie",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    assert not any(a in ("search_messages", "list_unread") for a, *_ in calls)
    assert any(a == "read_message" and mid == "m2" for a, _, mid in calls)
    assert r2["reply"] == "email_reply"
    assert "Natalie" in r2["message"] or "Body text" in r2["message"]


def test_unread_then_descriptive_hr_open_no_search(
    app, make_user, connect_account, monkeypatch,
):
    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    monkeypatch.setitem(app.config, "LLM_ASSIST_ENABLED", False)
    conv = Conversation(user_id=str(user.id)).save()
    calls = _unread_turn(user, app, str(conv.id), monkeypatch)
    calls.clear()
    r2 = collect_service.collect(
        user, app.config, "Open the HR one",
        state={}, conversation_id=str(conv.id), now=NOW,
    )
    assert not any(a in ("search_messages", "list_unread") for a, *_ in calls)
    assert any(a == "read_message" and mid == "m0" for a, _, mid in calls)
    assert r2["reply"] == "email_reply"
