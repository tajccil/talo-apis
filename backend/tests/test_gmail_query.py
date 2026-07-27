"""Tests for the natural-language → Gmail search-query builder."""
from datetime import datetime

from app.automation import gmail_query

NOW = datetime(2026, 7, 9, 10, 30)  # a fixed "today" for deterministic dates


def q(text, user=None):
    return gmail_query.build_gmail_query(text, NOW, user=user)


def test_today_becomes_a_date_range():
    # "today" = 2026/07/09; Gmail's before: is exclusive, so use the next day.
    assert q("what mails did I get today") == "after:2026/07/09 before:2026/07/10"


def test_yesterday_becomes_a_date_range():
    assert q("emails from yesterday") == "after:2026/07/08 before:2026/07/09"


def test_last_n_days():
    assert q("mails in the last 3 days") == "newer_than:3d"


def test_this_week_and_month():
    assert q("emails this week") == "newer_than:7d"
    assert q("mail this month") == "newer_than:30d"


def test_unread_flag():
    assert q("show me unread mail") == "in:inbox is:unread"


def test_attachment_flag():
    assert q("emails with attachments") == "has:attachment"


def test_sender_extraction_with_no_user_falls_back_to_literal_quoted_search():
    # Without a user there's no Person store to resolve against; Gmail's own
    # from: operator already matches this against a sender's display name too,
    # not just the address, so a quoted literal search is still useful. (The
    # hint is lowercase because extraction runs on the already-lowercased
    # working text -- Gmail's search is case-insensitive anyway.)
    assert q("mails from Amazon") == 'from:"amazon"'


def test_sender_extraction_is_multi_word_aware():
    # The old single-token regex would have produced "from:John" and dropped
    # "Smith" as a leftover keyword -- multi-word names must resolve as one hint.
    assert q("mails from John Smith") == 'from:"john smith"'


def test_sender_plus_time():
    # order: date range, then sender
    assert q("unread mails from boss today") == (
        'after:2026/07/09 before:2026/07/10 is:unread from:"boss"'
    )


def test_sender_stops_at_topic_word():
    # "from John Smith about the invoice" -> sender is "John Smith", and
    # "invoice" still triggers its own action-category term (see below) rather
    # than being glued onto the sender as a leftover keyword. Action-category
    # terms are built before the sender clause, so the term comes first.
    assert q("mails from John Smith about the invoice") == (
        '("invoice" OR "bill") from:"john smith"'
    )


def test_leftover_keywords_kept():
    assert q("emails about the quarterly report") == "quarterly report"


def test_from_time_word_is_not_a_sender():
    # "from yesterday" is a date phrase, not a sender named "yesterday".
    assert q("mails from yesterday") == "after:2026/07/08 before:2026/07/09"


def test_existing_gmail_syntax_passes_through():
    assert q("from:alice is:unread") == "from:alice is:unread"
    assert q("newer_than:2d") == "newer_than:2d"


def test_empty_defaults_to_inbox():
    assert q("show me my mail") == "in:inbox"
    assert q("") == ""


def test_is_search_refinement():
    assert gmail_query.is_search_refinement("yesterday")
    assert gmail_query.is_search_refinement("today")
    assert gmail_query.is_search_refinement("this week")
    assert gmail_query.is_search_refinement("unread")
    assert gmail_query.is_search_refinement("from Amazon")
    assert not gmail_query.is_search_refinement("what's the weather")
    assert not gmail_query.is_search_refinement("")


# --- folder / category awareness -------------------------------------------

def test_starred_folder():
    assert q("show me my starred emails") == "is:starred"


def test_important_folder():
    assert q("any important email") == "is:important"


def test_spam_folder():
    assert q("check my spam") == "in:spam"


def test_trash_folder():
    assert q("show me trash") == "in:trash"


def test_sent_folder():
    assert q("show sent email") == "in:sent"


def test_drafts_folder_operator():
    # gmail_search_messages itself can also be asked for drafts via the
    # generic search path (e.g. "search my drafts for X") -- separate from the
    # dedicated gmail_list_drafts tool the router points bare "draft" at.
    assert q("find drafts about the budget") == "in:drafts budget"


def test_promotions_category():
    assert q("show me promotions") == "category:promotions"


def test_social_category():
    assert q("check social emails") == "category:social"


def test_forums_category():
    assert q("show me forums") == "category:forums"


def test_primary_inbox_category():
    assert q("show me my primary inbox") == "category:primary"


# --- action-based / semantic categories ------------------------------------

def test_invoices_category():
    assert q("what invoices do I have") == '("invoice" OR "bill")'


def test_approvals_category():
    assert q("what approvals are pending") == '("approval" OR "please approve" OR "awaiting your approval")'


def test_meeting_invitations_category():
    assert q("what meeting invitations arrived today") == (
        'after:2026/07/09 before:2026/07/10 ("invite" OR "invitation")'
    )


def test_resumes_category():
    assert q("any resumes in my inbox") == '("resume" OR "CV" OR "curriculum vitae")'


def test_purchase_order_category():
    assert q("find the purchase order") == '("purchase order" OR "PO number")'


def test_contract_category():
    assert q("show me the contract") == '("contract" OR "agreement" OR "NDA")'


def test_travel_confirmation_category():
    assert q("find my travel confirmation") == '("booking confirmation" OR "itinerary" OR "reservation")'


def test_otp_category():
    assert q("find my otp") == '("OTP" OR "one-time password" OR "verification code")'


def test_receipt_category():
    assert q("find my receipt") == '("receipt")'


def test_shipping_category():
    assert q("show me shipping") == '("shipped" OR "tracking" OR "delivery")'


def test_job_application_category():
    assert q("find job applications") == '("application" OR "position")'


# --- resolve_sender_clause (used directly by build_gmail_query when a user is
# supplied) ------------------------------------------------------------------

def test_resolve_sender_clause_no_candidates_falls_back_to_literal(monkeypatch):
    monkeypatch.setattr(
        "app.services.sender_resolution_service.find_matching_senders",
        lambda user, hint: [],
    )
    assert gmail_query.resolve_sender_clause(object(), "Nobody") == 'from:"Nobody"'


def test_resolve_sender_clause_one_candidate(monkeypatch):
    monkeypatch.setattr(
        "app.services.sender_resolution_service.find_matching_senders",
        lambda user, hint: [{"name": "Taj", "emails": ["taj.shaik@cortexcraft.com"]}],
    )
    assert gmail_query.resolve_sender_clause(object(), "Taj") == "from:taj.shaik@cortexcraft.com"


def test_resolve_sender_clause_multiple_candidates_are_grouped_with_or(monkeypatch):
    monkeypatch.setattr(
        "app.services.sender_resolution_service.find_matching_senders",
        lambda user, hint: [
            {"name": "Shaik Tajuddin", "emails": ["tajuddin@cortexcraft.com"]},
            {"name": "Taj Shaik", "emails": ["taj.shaik@cortexcraft.com"]},
        ],
    )
    clause = gmail_query.resolve_sender_clause(object(), "Taj")
    assert clause == "(from:tajuddin@cortexcraft.com OR from:taj.shaik@cortexcraft.com)"


def test_resolve_sender_clause_goes_through_the_full_cascade(monkeypatch):
    """resolve_sender_clause must call resolve_person_candidates (Contacts ->
    Gmail -> Outlook), not just the Contacts-only find_matching_senders --
    proven here by making the DB-only function fail if it's ever reached
    directly, while the cascade itself is mocked to return a live-search hit."""
    def _boom(user, hint):
        raise AssertionError("resolve_sender_clause must call the full cascade, not find_matching_senders directly")

    monkeypatch.setattr("app.services.sender_resolution_service.find_matching_senders", _boom)
    monkeypatch.setattr(
        "app.services.sender_resolution_service.resolve_person_candidates",
        lambda user, hint: [{"name": "Taj", "emails": ["taj.shaik@cortexcraft.ai"]}],
    )
    assert gmail_query.resolve_sender_clause(object(), "Taj") == "from:taj.shaik@cortexcraft.ai"


# --- is_broad_mail_listing ---------------------------------------------------

def test_broad_mail_listing_matches_unscoped_phrasing():
    for msg in ("what are my mails", "what are my emails?", "show me my inbox",
                "my inbox", "check my email", "list my mails"):
        assert gmail_query.is_broad_mail_listing(msg) is True, msg


def test_broad_mail_listing_excludes_a_narrower_qualifier():
    for msg in ("what are my mails from taj", "unread emails", "show me starred emails",
                "invoices in my inbox", "what emails do i have today", "check my email for invoices"):
        assert gmail_query.is_broad_mail_listing(msg) is False, msg
