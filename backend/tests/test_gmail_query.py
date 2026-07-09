"""Tests for the natural-language → Gmail search-query builder."""
from datetime import datetime

from app.automation import gmail_query

NOW = datetime(2026, 7, 9, 10, 30)  # a fixed "today" for deterministic dates


def q(text):
    return gmail_query.build_gmail_query(text, NOW)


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
    assert q("show me unread mail") == "is:unread"


def test_attachment_flag():
    assert q("emails with attachments") == "has:attachment"


def test_sender_extraction():
    # Gmail's from: is case-insensitive; the builder normalises to lowercase.
    assert q("mails from Amazon") == "from:amazon"


def test_sender_plus_time():
    # order: date range, then sender
    assert q("unread mails from boss today") == (
        "after:2026/07/09 before:2026/07/10 is:unread from:boss"
    )


def test_leftover_keywords_kept():
    assert q("emails about the invoice") == "invoice"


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
