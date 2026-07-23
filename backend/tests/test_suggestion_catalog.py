"""Epic E4 post-tool suggestion chips — executable, read-only email, context-aware."""
from __future__ import annotations

from types import SimpleNamespace

from app.automation import conversation_context as cc
from app.automation import suggestion_catalog as sc


def test_every_catalog_suggestion_is_executable():
    rows = sc.audit_catalog()
    assert rows, "catalog must not be empty"
    bad = [r for r in rows if not r["supported"]]
    assert not bad, f"unsupported chips: {bad}"


def test_email_suggestions_are_read_only():
    for tool, phrases in sc._TOOL_SUGGESTIONS.items():
        if sc.family_for_tool(tool) != "email":
            continue
        for phrase in phrases:
            assert not sc.is_email_write_suggestion(phrase), phrase
            target = sc.resolved_tool_for_phrase(phrase)
            assert target in sc._EMAIL_TOOLS, (phrase, target)
            assert target not in sc._FORBIDDEN_TARGET_TOOLS


def test_no_legacy_unsupported_chips():
    banned = {
        "Draft a reply",
        "Email this contact",
        "Invite someone to it",
        "Add a Google Meet link",
        "Check for a response later",
        "What should I wear today?",
        "Am I free tomorrow?",
        "Mark one complete",
        "Summarise these emails",
    }
    all_phrases = {p for phrases in sc._TOOL_SUGGESTIONS.values() for p in phrases}
    assert not (banned & all_phrases)


def test_max_four_and_word_count():
    for tool, phrases in sc._TOOL_SUGGESTIONS.items():
        chips = sc.finalize_suggestions(phrases, context_tool=tool, limit=4)
        assert len(chips) <= 4
        for c in chips:
            assert 2 <= sc.word_count(c) <= 5, c


def test_no_duplicate_stems_within_tool():
    for tool, phrases in sc._TOOL_SUGGESTIONS.items():
        chips = sc.finalize_suggestions(phrases + phrases, context_tool=tool)
        keys = [sc._dedup_key(c) for c in chips]
        assert len(keys) == len(set(keys)), (tool, chips)


def test_context_aware_no_cross_family():
    # Email context must not keep a calendar chip.
    mixed = ["Show unread emails", "Create a new event", "Search contact"]
    out = sc.finalize_suggestions(mixed, context_tool="gmail_search_messages")
    assert out == ["Show unread emails"]
    assert all(sc.family_for_tool(sc.resolved_tool_for_phrase(c)) == "email" for c in out)

    cal = sc.finalize_suggestions(
        ["Create a new event", "Show unread emails", "Create task"],
        context_tool="calendar_list_events",
    )
    assert "Show unread emails" not in cal
    assert all(sc.family_for_tool(sc.resolved_tool_for_phrase(c)) == "calendar" for c in cal)


def test_follow_up_suggestions_uses_catalog(monkeypatch):
    monkeypatch.setattr("app.automation.llm_extractor.is_enabled", lambda cfg: False)
    schema = SimpleNamespace(tool="calendar_create_event")
    chips = cc.follow_up_suggestions({}, schema, "", "done")
    assert chips
    assert len(chips) <= 4
    assert "Edit event" in chips or "View today's calendar" in chips
    assert "Add a Google Meet link" not in chips
    assert "Invite someone to it" not in chips


def test_follow_up_email_has_no_writes(monkeypatch):
    monkeypatch.setattr("app.automation.llm_extractor.is_enabled", lambda cfg: False)
    schema = SimpleNamespace(tool="gmail_search_messages")
    chips = cc.follow_up_suggestions({}, schema, "", "show my mail")
    assert chips
    for c in chips:
        assert not sc.is_email_write_suggestion(c)
    assert "Draft a reply" not in chips


def test_llm_write_suggestions_filtered(monkeypatch):
    monkeypatch.setattr("app.automation.llm_extractor.is_enabled", lambda cfg: True)
    monkeypatch.setattr(
        "app.automation.llm_extractor.suggest",
        lambda *a, **k: ["Draft a reply", "Reply all", "Show unread emails", "Compose email"],
    )
    schema = SimpleNamespace(tool="gmail_search_messages")
    chips = cc.follow_up_suggestions({}, schema, "hist", "mail")
    assert "Draft a reply" not in chips
    assert "Reply all" not in chips
    assert "Compose email" not in chips
    assert "Show unread emails" in chips


def test_contacts_and_tasks_chips_route(monkeypatch):
    monkeypatch.setattr("app.automation.llm_extractor.is_enabled", lambda cfg: False)
    contact_chips = cc.follow_up_suggestions(
        {}, SimpleNamespace(tool="contacts_list_contacts"), "", "contacts",
    )
    assert set(contact_chips) <= {
        "Search contact", "Create contact", "Edit contact", "Delete contact",
    }
    for c in contact_chips:
        assert sc.family_for_tool(sc.resolved_tool_for_phrase(c)) == "contacts"

    task_chips = cc.follow_up_suggestions(
        {}, SimpleNamespace(tool="tasks_list_tasks"), "", "tasks",
    )
    assert len(task_chips) <= 4
    for c in task_chips:
        assert sc.family_for_tool(sc.resolved_tool_for_phrase(c)) == "tasks"


def test_audit_rows_have_required_fields():
    row = sc.audit_catalog()[0]
    assert {"context_tool", "suggestion", "family", "resolved_tool", "supported", "action"} <= set(row)


def test_outlook_email_catalog_parity_with_gmail():
    gmail = sc.catalog_for_tool("gmail_list_unread")
    outlook = sc.catalog_for_tool("outlook_mail_list_unread")
    assert gmail
    assert gmail == outlook
    for phrase in outlook:
        assert not sc.is_email_write_suggestion(phrase)
        resolved = sc.resolved_tool_for_phrase(
            phrase, preferred_provider="microsoft", context_tool="outlook_mail_list_unread",
        )
        assert resolved in sc._EMAIL_TOOLS
        assert resolved.startswith("outlook_mail_")


def test_provider_align_only_outlook(monkeypatch, make_user):
    user = make_user()

    def _has(u, key):
        return key in ("outlook_mail", "outlook_calendar", "outlook_contacts", "microsoft_todo")

    monkeypatch.setattr("app.integrations.core.permission_policy.has_service", _has)
    assert sc.align_tool_for_connections("gmail_list_unread", user=user) == "outlook_mail_list_unread"
    chips = sc.catalog_for_tool("gmail_search_messages", user=user)
    assert chips == sc.catalog_for_tool("outlook_mail_search_messages")
    for c in chips:
        tool = sc.resolved_tool_for_phrase(c, user=user, context_tool="outlook_mail_search_messages")
        assert tool.startswith("outlook_mail_")


def test_provider_align_only_gmail(monkeypatch, make_user):
    user = make_user()

    def _has(u, key):
        return key in ("gmail", "calendar", "contacts", "tasks", "meet")

    monkeypatch.setattr("app.integrations.core.permission_policy.has_service", _has)
    assert sc.align_tool_for_connections("outlook_mail_list_unread", user=user) == "gmail_list_unread"
    chips = sc.catalog_for_tool("outlook_mail_search_messages", user=user)
    assert chips == sc.catalog_for_tool("gmail_search_messages")
    for c in chips:
        tool = sc.resolved_tool_for_phrase(c, user=user, context_tool="gmail_search_messages")
        assert tool.startswith("gmail_")


def test_provider_align_both_uses_preferred(monkeypatch, make_user):
    user = make_user()
    monkeypatch.setattr(
        "app.integrations.core.permission_policy.has_service",
        lambda u, key: True,
    )
    assert sc.align_tool_for_connections(
        "gmail_list_unread", user=user, preferred_provider="microsoft",
    ) == "outlook_mail_list_unread"
    assert sc.align_tool_for_connections(
        "outlook_mail_list_unread", user=user, preferred_provider="google",
    ) == "gmail_list_unread"
    # No preference: keep the active tool.
    assert sc.align_tool_for_connections("outlook_mail_list_unread", user=user) == "outlook_mail_list_unread"


def test_every_chip_maps_to_intent_and_family():
    for tool, phrases in sc._TOOL_SUGGESTIONS.items():
        side = sc.provider_side_for_tool(tool)
        for phrase in phrases:
            resolved = sc.resolved_tool_for_phrase(
                phrase, preferred_provider=side, context_tool=tool,
            )
            assert resolved, f"{tool}: {phrase}"
            assert sc.family_for_tool(resolved) == sc.family_for_tool(tool), (tool, phrase, resolved)
            assert sc.is_executable_suggestion(
                phrase, context_tool=tool, preferred_provider=side,
            )


def test_follow_up_outlook_email_chips(monkeypatch):
    monkeypatch.setattr("app.automation.llm_extractor.is_enabled", lambda cfg: False)
    schema = SimpleNamespace(tool="outlook_mail_search_messages")
    chips = cc.follow_up_suggestions({}, schema, "", "show my mail", preferred_provider="microsoft")
    assert chips
    assert "Draft a reply" not in chips
    for c in chips:
        assert not sc.is_email_write_suggestion(c)
        assert sc.resolved_tool_for_phrase(
            c, preferred_provider="microsoft", context_tool=schema.tool,
        ).startswith("outlook_mail_")
