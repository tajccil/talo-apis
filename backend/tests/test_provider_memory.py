"""Conversation-scoped provider memory — stop re-asking "Google or Microsoft?".

Once a provider is chosen/used in a conversation it's remembered and reused, so
provider-neutral routing (chat + orchestrator) never re-asks. An explicit cue in
the current message still wins.
"""
from __future__ import annotations

from app.automation import collect_service
from app.integrations.core import scope_registry
from app.models.connected_account import ConnectedAccount
from app.models.conversation import Conversation


def _connect(user, provider, service_key):
    scopes = list(scope_registry.required_scopes_for(service_key))
    a = ConnectedAccount.objects(user_id=str(user.id), provider=provider).first()
    if a is not None:
        a.granted_scopes = sorted(set(a.granted_scopes or []) | set(scopes))
        a.save()
        return
    ConnectedAccount(
        user_id=str(user.id), provider=provider, provider_account_id=f"{provider}-{user.id}",
        granted_scopes=scopes, connection_status="active", encrypted_refresh_token="x",
    ).save()


def _both(user):
    _connect(user, "google", "calendar")
    _connect(user, "microsoft", "outlook_calendar")


def test_remember_and_recall_roundtrip(app, make_user):
    user = make_user()
    conv = Conversation(user_id=str(user.id)).save()
    assert collect_service._recall_provider(str(conv.id)) is None
    collect_service._remember_provider(str(conv.id), "microsoft")
    assert collect_service._recall_provider(str(conv.id)) == "microsoft"
    # "both" (and junk) are never remembered as a preference.
    collect_service._remember_provider(str(conv.id), "both")
    assert collect_service._recall_provider(str(conv.id)) == "microsoft"


def test_write_twin_asks_without_memory_then_reuses(app, make_user):
    user = make_user()
    _both(user)
    # Both connected, no cue, no memory -> a write must ask.
    _tool, ask, prov = collect_service._route_by_connection(user, "calendar_create_event", "add an event")
    assert ask is True and prov is None
    # With a remembered provider, it resolves silently — no re-ask.
    tool2, ask2, prov2 = collect_service._route_by_connection(
        user, "calendar_create_event", "add an event", preferred="microsoft")
    assert ask2 is False and prov2 == "microsoft" and tool2 == "outlook_calendar_create_event"


def test_read_twin_prefers_memory_over_both(app, make_user):
    user = make_user()
    _both(user)
    _tool, _ask, prov = collect_service._route_by_connection(user, "calendar_list_events", "what's on my calendar")
    assert prov == "both"  # no memory -> checks both (nothing to duplicate)
    _tool2, ask2, prov2 = collect_service._route_by_connection(
        user, "calendar_list_events", "what's on my calendar", preferred="google")
    assert prov2 == "google" and ask2 is False


def test_explicit_cue_beats_memory(app, make_user):
    user = make_user()
    _both(user)
    _tool, _ask, prov = collect_service._route_by_connection(
        user, "calendar_create_event", "add it to my google calendar", preferred="microsoft")
    assert prov == "google"  # the message's explicit cue wins over the remembered provider


def test_orchestrator_wrapper_reuses_preferred(app, make_user):
    user = make_user()
    _both(user)
    # Orchestrator wrapper: a write twin with no memory asks...
    _tool, ask = collect_service.route_tool_for_provider(user, "calendar_create_event", "add event")
    assert ask is True
    # ...but reuses the remembered provider instead of re-asking.
    tool2, ask2 = collect_service.route_tool_for_provider(
        user, "calendar_create_event", "add event", preferred="google")
    assert ask2 is False and tool2 == "calendar_create_event"
