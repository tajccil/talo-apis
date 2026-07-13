"""Microsoft-only chat intents (OneNote, Teams) and the twin drift guard.

OneNote and Teams have no Google equivalent, so they route directly to their
Microsoft tool and gate on that connection. The drift guard keeps the provider
twin table honest: every twin tool must be a real, registered capability with a
schema, so a rename can never silently strand a route.
"""
from __future__ import annotations

import pytest

from app.automation import collect_service, intent_router, intent_schemas, tool_registry
from app.integrations.core import crypto, scope_registry
from app.models import ConnectedAccount


def _connect_ms(user, service_key):
    return ConnectedAccount(
        user_id=str(user.id), provider="microsoft", provider_account_id="ms-oid-1",
        granted_scopes=list(scope_registry.scopes_for(service_key)),
        connection_status="active", encrypted_refresh_token=crypto.encrypt("rt"),
    ).save()


# --- drift guard ---------------------------------------------------------
def test_every_twin_tool_is_a_real_capability_with_a_schema():
    catalog = {s.name for s in tool_registry.catalog()}
    for google_tool, (intent, tool) in intent_schemas._MS_TWINS.items():
        assert intent_schemas.for_tool(google_tool) is not None, google_tool
        assert tool in catalog, f"{tool} is not a registered capability"
        assert intent_schemas.for_tool(tool) is not None, f"{tool} has no schema"


# --- OneNote -------------------------------------------------------------
@pytest.mark.parametrize("message,tool", [
    ("create a note titled Ideas", "onenote_create_page"),
    ("add a note about the sprint", "onenote_create_page"),
    ("search my notes for budget", "onenote_search_pages"),
    ("show my notes", "onenote_list_pages"),
    ("list my notebooks", "onenote_list_notebooks"),
])
def test_onenote_messages_route_to_onenote_tools(message, tool):
    routed = intent_router.route(message)
    assert routed["suggestions"] and routed["suggestions"][0]["tool"] == tool


def test_onenote_create_gates_on_connection(app, make_user):
    result = collect_service.collect(make_user(), app.config, "create a note titled Ideas", state={})
    assert result["matched"] is True
    assert result["tool"] == "onenote_create_page"
    assert result["connected"] is False  # not connected -> UI prompts to connect


def test_onenote_create_is_connected_once_linked(app, make_user):
    user = make_user()
    _connect_ms(user, "onenote")
    result = collect_service.collect(user, app.config, "create a note titled Ideas", state={})
    assert result["tool"] == "onenote_create_page"
    assert result["connected"] is True


# --- Teams ---------------------------------------------------------------
@pytest.mark.parametrize("message,tool", [
    ("list my teams", "microsoft_teams_list_teams"),
    ("show my teams chats", "microsoft_teams_list_chats"),
    ("my chats", "microsoft_teams_list_chats"),
])
def test_teams_messages_route_to_teams_tools(message, tool):
    routed = intent_router.route(message)
    assert routed["suggestions"] and routed["suggestions"][0]["tool"] == tool


def test_teams_list_gates_on_connection(app, make_user):
    user = make_user()
    _connect_ms(user, "microsoft_teams")
    result = collect_service.collect(user, app.config, "list my teams", state={})
    assert result["tool"] == "microsoft_teams_list_teams"
    assert result["connected"] is True
