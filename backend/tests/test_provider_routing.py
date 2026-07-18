"""Provider-aware routing: use whichever provider is connected.

Every paired intent (mail, calendar, meet, tasks, contacts) must run against the
connected provider -- the same mechanism email already used, now generalised.
With only Microsoft connected, "add an event" / "add a task" / "save a contact"
must resolve to the Outlook / To Do / Outlook Contacts tool rather than
reporting that Google isn't connected.
"""
from __future__ import annotations

import pytest

from app.automation import collect_service
from app.integrations.core import crypto, scope_registry
from app.models import ConnectedAccount

# (google_tool, microsoft_tool, google_service, microsoft_service)
# Write twins: running both would duplicate a real action (send/create), so
# ambiguity with no cue must still ask for a single provider.
PAIRS = [
    ("calendar_create_event", "outlook_calendar_create_event", "calendar", "outlook_calendar"),
    ("meet_create_meeting", "outlook_calendar_create_meeting", "meet", "outlook_calendar"),
    ("tasks_create_task", "microsoft_todo_create_task", "tasks", "microsoft_todo"),
    ("gmail_send_message", "outlook_mail_send_message", "gmail", "outlook_mail"),
]

# Read twins: nothing is duplicated by checking both, so ambiguity with no cue
# must default straight to "both" (merge + label source) instead of asking.
READ_PAIRS = [
    ("calendar_list_events", "outlook_calendar_list_events", "calendar", "outlook_calendar"),
    ("gmail_search_messages", "outlook_mail_search_messages", "gmail", "outlook_mail"),
    ("contacts_search_contacts", "outlook_contacts_search_contacts", "contacts", "outlook_contacts"),
]


def _grant(user, provider, service_key, account_id):
    scopes = scope_registry.scopes_for(service_key)
    acct = ConnectedAccount.objects(user_id=str(user.id), provider=provider).first()
    if acct:
        acct.granted_scopes = sorted(set(acct.granted_scopes) | set(scopes))
        acct.save()
        return acct
    return ConnectedAccount(
        user_id=str(user.id), provider=provider, provider_account_id=account_id,
        granted_scopes=list(scopes), connection_status="active",
        encrypted_refresh_token=crypto.encrypt("rt"),
    ).save()


def _connect_google(user, service_key):
    return _grant(user, "google", service_key, user.google_subject_id)


def _connect_ms(user, service_key):
    return _grant(user, "microsoft", service_key, "ms-oid-1")


def _route(user, tool, message=""):
    return collect_service._route_by_connection(user, tool, message)


# --- the routing matrix, applied to every paired intent (read + write) ---
# _route_by_connection returns (tool, ask_provider, provider) -- provider is
# "google"/"microsoft"/"both"/None, used by the caller to run a read twin
# against both connectors, or to remember which prompt is pending. Only-one-
# connected and explicit-cue routing behave identically for reads and writes,
# so these run over both PAIRS (write) and READ_PAIRS (read) — the one place
# they diverge is the no-cue-both-connected default, tested separately below.
@pytest.mark.parametrize("g_tool,m_tool,g_svc,m_svc", PAIRS + READ_PAIRS)
def test_only_microsoft_connected_routes_to_microsoft(app, make_user, g_tool, m_tool, g_svc, m_svc):
    user = make_user()
    _connect_ms(user, m_svc)
    assert _route(user, g_tool) == (m_tool, False, "microsoft")


@pytest.mark.parametrize("g_tool,m_tool,g_svc,m_svc", PAIRS + READ_PAIRS)
def test_only_google_connected_routes_to_google(app, make_user, g_tool, m_tool, g_svc, m_svc):
    user = make_user()
    _connect_google(user, g_svc)
    assert _route(user, g_tool) == (g_tool, False, "google")


@pytest.mark.parametrize("g_tool,m_tool,g_svc,m_svc", PAIRS)
def test_both_connected_no_cue_asks_for_a_write(app, make_user, g_tool, m_tool, g_svc, m_svc):
    """Sending/creating on both accounts at once would duplicate a real
    action, so a write with no cue must still ask for a single provider."""
    user = make_user()
    _connect_google(user, g_svc)
    _connect_ms(user, m_svc)
    assert _route(user, g_tool) == (g_tool, True, None)


@pytest.mark.parametrize("g_tool,m_tool,g_svc,m_svc", READ_PAIRS)
def test_both_connected_no_cue_reads_default_to_both(app, make_user, g_tool, m_tool, g_svc, m_svc):
    """Checking both accounts duplicates nothing, so a read with no cue must
    default straight to "both" (merge + label source) instead of asking —
    the user should never have to pick just to see their calendar/mail."""
    user = make_user()
    _connect_google(user, g_svc)
    _connect_ms(user, m_svc)
    assert _route(user, g_tool) == (g_tool, False, "both")


@pytest.mark.parametrize("g_tool,m_tool,g_svc,m_svc", PAIRS + READ_PAIRS)
def test_both_connected_cue_picks_provider(app, make_user, g_tool, m_tool, g_svc, m_svc):
    user = make_user()
    _connect_google(user, g_svc)
    _connect_ms(user, m_svc)
    assert _route(user, g_tool, "do it on microsoft") == (m_tool, False, "microsoft")
    assert _route(user, g_tool, "use my google account") == (g_tool, False, "google")


@pytest.mark.parametrize("g_tool,m_tool,g_svc,m_svc", PAIRS + READ_PAIRS)
def test_both_connected_both_cue_resolves_to_both(app, make_user, g_tool, m_tool, g_svc, m_svc):
    """"both"/"either" is recognized instead of falling through to ask_provider —
    the caller decides read (run both, merge) vs write (ask for one) from there."""
    user = make_user()
    _connect_google(user, g_svc)
    _connect_ms(user, m_svc)
    assert _route(user, g_tool, "use both") == (g_tool, False, "both")
    assert _route(user, g_tool, "check either account") == (g_tool, False, "both")


def test_neither_connected_honours_cue_for_connect_prompt(app, make_user):
    """So the connect prompt names the provider the user actually asked for."""
    user = make_user()
    assert _route(user, "gmail_send_message", "send via outlook") == ("outlook_mail_send_message", False, "microsoft")
    assert _route(user, "gmail_send_message", "no cue here") == ("gmail_send_message", False, None)


def test_unpaired_tools_pass_through(app, make_user):
    user = make_user()
    _connect_ms(user, "onenote")
    for tool in ("onenote_create_page", "maps_search_places", "weather_current"):
        assert _route(user, tool, "anything") == (tool, False, None)


# --- end-to-end through collect() ----------------------------------------
def test_collect_adds_event_to_outlook_when_only_microsoft(app, make_user):
    user = make_user()
    _connect_ms(user, "outlook_calendar")
    result = collect_service.collect(
        user, app.config, "add an event called Sync tomorrow at 4pm for 1 hour", state={},
    )
    assert result["matched"] is True
    assert result["tool"] == "outlook_calendar_create_event"
    assert result["connected"] is True


def test_collect_creates_task_on_microsoft_todo_when_only_microsoft(app, make_user):
    user = make_user()
    _connect_ms(user, "microsoft_todo")
    result = collect_service.collect(user, app.config, "create a task: buy milk", state={})
    assert result["matched"] is True
    assert result["tool"] == "microsoft_todo_create_task"
    assert result["connected"] is True


def test_collect_still_uses_google_when_only_google(app, make_user):
    user = make_user()
    _connect_google(user, "calendar")
    result = collect_service.collect(user, app.config, "add an event called Sync tomorrow at 4pm", state={})
    assert result["tool"] == "calendar_create_event"
    assert result["connected"] is True


# --- "both" disambiguation: carries state, resumes, and doesn't loop --------
# All three tests below use a WRITE twin ("send an email...") for the initial
# ask_provider turn — since Fix 1, a read never asks in the first place (it
# auto-merges immediately, see test_read_with_no_cue_merges_on_the_first_turn
# below), so only a write still exercises the clarify_provider/pending_provider
# state-carrying mechanism this section is about.
def test_clarify_provider_carries_state_for_next_turn(app, make_user):
    """A bare ask_provider reply must carry a `state` naming the pending tool —
    otherwise the next turn has no memory of the question it just asked and
    "both"/"google"/etc. just re-triggers the same prompt forever."""
    user = make_user()
    _connect_google(user, "gmail")
    _connect_ms(user, "outlook_mail")
    result = collect_service.collect(user, app.config, "send an email about the launch", state={})
    assert result["matched"] is False
    assert result["reply"] == "clarify_provider"
    pending = result["state"]["calendar_context"]["pending_provider"]
    assert pending["tool"] == "gmail_send_message"
    assert pending["message"] == "send an email about the launch"


def test_read_with_no_cue_merges_on_the_first_turn(app, make_user, monkeypatch):
    """Since Fix 1, a read never asks which provider to use — the very first
    "what's on my calendar today" (no prior turn, no "both" ever said) must
    already merge both accounts and label the source, in one turn.

    Deliberately NOT the bare "what do I have today" phrasing here -- that now
    routes to the merged calendar+tasks daily-overview answer instead (see
    daily_overview.py), a separate, later feature that supersedes this
    message for exercising the both-providers-calendar-only merge path.
    """
    user = make_user()
    _connect_google(user, "calendar")
    _connect_ms(user, "outlook_calendar")

    def fake_run_read(_user, name, _params):
        return {"events": [{"summary": "Standup" if name == "calendar_list_events" else "1:1 with Sam"}]}

    monkeypatch.setattr(collect_service.tool_registry, "run_read", fake_run_read)
    result = collect_service.collect(user, app.config, "what's on my calendar today", state={})
    assert result["matched"] is False
    assert result["reply"] == "both_providers_result"
    assert "Standup" in result["message"]
    assert "1:1 with Sam" in result["message"]


def test_both_providers_merge_lists_every_event_no_truncation(app, make_user, monkeypatch):
    """_summarize_read used to cap at the first 5 titles + a bare count
    ("and N more") -- the one place in the codebase that violated "always
    list everything." Six Google events must all appear, with their times."""
    user = make_user()
    _connect_google(user, "calendar")
    _connect_ms(user, "outlook_calendar")

    google_events = [
        {"summary": f"Event {i}", "start": {"dateTime": f"2026-07-18T{9 + i:02d}:00:00+00:00"}}
        for i in range(6)
    ]

    def fake_run_read(_user, name, _params):
        return {"events": google_events if name == "calendar_list_events" else []}

    monkeypatch.setattr(collect_service.tool_registry, "run_read", fake_run_read)
    result = collect_service.collect(user, app.config, "what's on my calendar today", state={})
    assert result["reply"] == "both_providers_result"
    for i in range(6):
        assert f"Event {i}" in result["message"]
    assert "more" not in result["message"].lower()


def test_both_providers_merge_lists_every_mail_no_truncation(app, make_user, monkeypatch):
    """"unread emails" (gmail_list_unread), not a gmail_search_messages
    phrasing -- avoids the separate single-provider deep-read interception
    (email_flow.wants_deep_read), which is a different feature from the
    both-providers merge this test targets."""
    user = make_user()
    _connect_google(user, "gmail")
    _connect_ms(user, "outlook_mail")

    google_messages = [
        {"subject": f"Subject {i}", "from": f"sender{i}@x.com"} for i in range(6)
    ]

    def fake_run_read(_user, name, _params):
        return {"query": "in:inbox", "messages": google_messages if name == "gmail_list_unread" else []}

    monkeypatch.setattr(collect_service.tool_registry, "run_read", fake_run_read)
    result = collect_service.collect(user, app.config, "unread emails", state={})
    assert result["reply"] == "both_providers_result"
    for i in range(6):
        assert f"Subject {i}" in result["message"]
    assert "more" not in result["message"].lower()


def test_both_reply_not_allowed_for_a_write_asks_again(app, make_user):
    """Sending/creating on both accounts at once would duplicate a real
    side effect -- "both" must re-ask for a single provider, not silently run
    twice, and must NOT be the identical original question (that's the loop
    the user hit)."""
    user = make_user()
    _connect_google(user, "gmail")
    _connect_ms(user, "outlook_mail")
    first = collect_service.collect(user, app.config, "send an email about the launch", state={})
    assert first["reply"] == "clarify_provider"

    second = collect_service.collect(user, app.config, "both", state=first["state"])
    assert second["reply"] == "clarify_provider"
    assert second["message"] != first["message"]
    assert second["state"]["calendar_context"]["pending_provider"]["tool"] == "gmail_send_message"


def test_unrelated_reply_drops_pending_provider_instead_of_looping(app, make_user):
    """If the user ignores the question entirely, the stale prompt must not
    keep resurfacing on an unrelated later message."""
    user = make_user()
    _connect_google(user, "gmail")
    _connect_ms(user, "outlook_mail")
    first = collect_service.collect(user, app.config, "send an email about the launch", state={})
    assert first["reply"] == "clarify_provider"

    second = collect_service.collect(user, app.config, "what's the weather in Bengaluru?", state=first["state"])
    assert second.get("reply") != "clarify_provider"
    assert second.get("intent") == "weather_current"
