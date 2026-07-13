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
PAIRS = [
    ("calendar_create_event", "outlook_calendar_create_event", "calendar", "outlook_calendar"),
    ("meet_create_meeting", "outlook_calendar_create_meeting", "meet", "outlook_calendar"),
    ("tasks_create_task", "microsoft_todo_create_task", "tasks", "microsoft_todo"),
    ("contacts_search_contacts", "outlook_contacts_search_contacts", "contacts", "outlook_contacts"),
    ("gmail_send_message", "outlook_mail_send_message", "gmail", "outlook_mail"),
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


# --- the routing matrix, applied to every paired intent ------------------
@pytest.mark.parametrize("g_tool,m_tool,g_svc,m_svc", PAIRS)
def test_only_microsoft_connected_routes_to_microsoft(app, make_user, g_tool, m_tool, g_svc, m_svc):
    user = make_user()
    _connect_ms(user, m_svc)
    assert _route(user, g_tool) == (m_tool, False)


@pytest.mark.parametrize("g_tool,m_tool,g_svc,m_svc", PAIRS)
def test_only_google_connected_routes_to_google(app, make_user, g_tool, m_tool, g_svc, m_svc):
    user = make_user()
    _connect_google(user, g_svc)
    assert _route(user, g_tool) == (g_tool, False)


@pytest.mark.parametrize("g_tool,m_tool,g_svc,m_svc", PAIRS)
def test_both_connected_no_cue_asks(app, make_user, g_tool, m_tool, g_svc, m_svc):
    user = make_user()
    _connect_google(user, g_svc)
    _connect_ms(user, m_svc)
    assert _route(user, g_tool) == (g_tool, True)


@pytest.mark.parametrize("g_tool,m_tool,g_svc,m_svc", PAIRS)
def test_both_connected_cue_picks_provider(app, make_user, g_tool, m_tool, g_svc, m_svc):
    user = make_user()
    _connect_google(user, g_svc)
    _connect_ms(user, m_svc)
    assert _route(user, g_tool, "do it on microsoft") == (m_tool, False)
    assert _route(user, g_tool, "use my google account") == (g_tool, False)


def test_neither_connected_honours_cue_for_connect_prompt(app, make_user):
    """So the connect prompt names the provider the user actually asked for."""
    user = make_user()
    assert _route(user, "gmail_send_message", "send via outlook") == ("outlook_mail_send_message", False)
    assert _route(user, "gmail_send_message", "no cue here") == ("gmail_send_message", False)


def test_unpaired_tools_pass_through(app, make_user):
    user = make_user()
    _connect_ms(user, "onenote")
    for tool in ("onenote_create_page", "maps_search_places", "weather_current"):
        assert _route(user, tool, "anything") == (tool, False)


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
