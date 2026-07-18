"""Outlook Mail: the connector, and provider-aware email routing.

The behaviour that matters: with only Outlook connected, "send an email" and
"what mail do I have" must run against Outlook rather than reporting that Google
isn't connected. Sending goes through preview + approval like every write.
"""
from __future__ import annotations

import pytest

from app.automation import collect_service, tool_registry
from app.integrations.core import crypto, scope_registry
from app.integrations.core import permission_policy as pp
from app.integrations.core.base_connector import WRITE
from app.integrations.core.permission_policy import ConfirmationRequiredError, NotConnectedError
from app.integrations.microsoft import auth as ms_auth
from app.integrations.microsoft import mail_connector as graph
from app.models import ConnectedAccount

MAIL_READ = "https://graph.microsoft.com/Mail.Read"
MAIL_SEND = "https://graph.microsoft.com/Mail.Send"


@pytest.fixture()
def connect_outlook_mail(app):
    def _connect(user):
        return ConnectedAccount(
            user_id=str(user.id),
            provider="microsoft",
            provider_account_id="ms-oid-1",
            granted_scopes=[MAIL_READ, MAIL_SEND, "offline_access"],
            connection_status="active",
            encrypted_refresh_token=crypto.encrypt("rt"),
        ).save()

    return _connect


@pytest.fixture()
def connect_gmail(app, connect_account):
    def _connect(user):
        return connect_account(user, [
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.send",
        ])

    return _connect


# --- service + tools -----------------------------------------------------
def test_outlook_mail_service_has_read_and_send_scopes():
    svc = scope_registry.get_service("outlook_mail")
    assert svc.provider == "microsoft"
    assert MAIL_READ in svc.scopes and MAIL_SEND in svc.scopes


def test_outlook_mail_tools_are_registered():
    names = {s.name for s in tool_registry.catalog()}
    assert {"outlook_mail_search_messages", "outlook_mail_list_unread",
            "outlook_mail_send_message"} <= names


def test_send_is_a_write_that_needs_confirmation():
    spec = tool_registry.get_spec("outlook_mail_send_message")
    assert spec.mode == WRITE
    assert spec.requires_confirmation is True


# --- reading -------------------------------------------------------------
def test_list_unread_reads_graph(app, make_user, connect_outlook_mail, monkeypatch):
    user = make_user()
    connect_outlook_mail(user)
    monkeypatch.setattr(graph, "list_messages", lambda account, **kw: [
        {"id": "1", "subject": "Hi", "from": "a@b.com", "is_read": False, "provider": "microsoft"},
    ])
    result = tool_registry.run_read(user, "outlook_mail_list_unread", {})
    assert result["count"] == 1
    assert result["messages"][0]["provider"] == "microsoft"


def test_reading_mail_without_a_connection_is_not_connected(app, make_user):
    with pytest.raises(NotConnectedError):
        tool_registry.run_read(make_user(), "outlook_mail_list_unread", {})


# --- sending: preview + approve -----------------------------------------
def test_sending_requires_confirmation(app, make_user, connect_outlook_mail):
    user = make_user()
    connect_outlook_mail(user)
    with pytest.raises(ConfirmationRequiredError):
        tool_registry.execute_write(
            user, "outlook_mail_send_message",
            {"to": "x@y.com", "subject": "Hi", "body": "yo"}, confirmed=False,
        )


def test_preview_warns_before_sending(app, make_user, connect_outlook_mail):
    user = make_user()
    connect_outlook_mail(user)
    preview = tool_registry.prepare_write(
        user, "outlook_mail_send_message", {"to": "x@y.com", "subject": "Hi", "body": "yo"},
    )
    assert preview["requires_confirmation"] is True
    assert "send a real email" in preview["preview"]["warning"]


def test_approved_send_hits_graph(app, make_user, connect_outlook_mail, monkeypatch):
    user = make_user()
    connect_outlook_mail(user)
    sent = {}

    def fake_send(account, *, to, subject, body):
        sent.update(to=to, subject=subject, body=body)
        return {"status": "sent", "to": to if isinstance(to, list) else [to], "provider": "microsoft"}

    monkeypatch.setattr(graph, "send_message", fake_send)
    result = tool_registry.execute_write(
        user, "outlook_mail_send_message",
        {"to": "x@y.com", "subject": "Hi", "body": "yo"}, confirmed=True,
    )
    assert result["status"] == "sent"
    assert sent["subject"] == "Hi"


def test_send_payload_shape(app, make_user, connect_outlook_mail, monkeypatch):
    """Graph wants message.toRecipients[].emailAddress.address and saveToSentItems."""
    captured = {}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured["url"] = url
        captured["json"] = json

        class R:
            status_code = 202
            def raise_for_status(self):
                return None
        return R()

    monkeypatch.setattr(graph.requests, "post", fake_post)
    monkeypatch.setattr(graph, "_access_token", lambda account: "tok")
    graph.send_message(object(), to=["a@b.com", "c@d.com"], subject="S", body="B")

    msg = captured["json"]["message"]
    assert captured["json"]["saveToSentItems"] is True
    assert msg["subject"] == "S"
    assert [r["emailAddress"]["address"] for r in msg["toRecipients"]] == ["a@b.com", "c@d.com"]


# --- provider-aware routing ---------------------------------------------
def _route(user, message, tool):
    return collect_service._route_by_connection(user, tool, message)


def test_only_outlook_connected_routes_email_to_outlook(app, make_user, connect_outlook_mail):
    user = make_user()
    connect_outlook_mail(user)
    assert _route(user, "send an email to bob", "gmail_send_message") == ("outlook_mail_send_message", False, "microsoft")
    assert _route(user, "what mail do I have", "gmail_list_unread") == ("outlook_mail_list_unread", False, "microsoft")


def test_only_gmail_connected_routes_email_to_gmail(app, make_user, connect_gmail):
    user = make_user()
    connect_gmail(user)
    assert _route(user, "send an email", "gmail_send_message") == ("gmail_send_message", False, "google")


def test_both_connected_no_cue_asks(app, make_user, connect_gmail, connect_outlook_mail):
    user = make_user()
    connect_gmail(user)
    connect_outlook_mail(user)
    tool, ask, provider = _route(user, "send an email to bob", "gmail_send_message")
    assert ask is True
    assert provider is None


def test_both_connected_outlook_cue_uses_outlook(app, make_user, connect_gmail, connect_outlook_mail):
    user = make_user()
    connect_gmail(user)
    connect_outlook_mail(user)
    assert _route(user, "send an outlook email to bob", "gmail_send_message") == ("outlook_mail_send_message", False, "microsoft")


def test_both_connected_gmail_cue_uses_gmail(app, make_user, connect_gmail, connect_outlook_mail):
    user = make_user()
    connect_gmail(user)
    connect_outlook_mail(user)
    assert _route(user, "send this over gmail", "outlook_mail_send_message") == ("gmail_send_message", False, "google")


def test_non_email_tool_is_untouched(app, make_user):
    assert _route(make_user(), "what's on my calendar", "calendar_list_events") == ("calendar_list_events", False, None)


def test_collect_asks_which_provider_when_both_connected(app, make_user, connect_gmail,
                                                         connect_outlook_mail, monkeypatch):
    user = make_user()
    connect_gmail(user)
    connect_outlook_mail(user)
    monkeypatch.setattr(collect_service, "_detect_tool", lambda *a, **k: "gmail_send_message")

    result = collect_service.collect(user, app.config, "email bob@x.com saying hi", state={})
    assert result["matched"] is False
    assert result["reply"] == "clarify_provider"
    assert "Google or Microsoft" in result["message"]


def test_collect_routes_to_outlook_when_only_outlook_connected(app, make_user,
                                                               connect_outlook_mail, monkeypatch):
    user = make_user()
    connect_outlook_mail(user)
    monkeypatch.setattr(collect_service, "_detect_tool", lambda *a, **k: "gmail_send_message")

    result = collect_service.collect(
        user, app.config, "email bob@x.com subject Hi body Hello", state={},
    )
    assert result["tool"] == "outlook_mail_send_message"
    assert result["connector"] == "outlook_mail"
    assert result["connected"] is True


# --- incremental scopes on connect --------------------------------------
def test_connecting_mail_requests_only_mail_scopes(app):
    _configure = app.config.update(
        MICROSOFT_OAUTH_CLIENT_ID="id", MICROSOFT_OAUTH_CLIENT_SECRET="sec",
    )
    with app.test_request_context():
        svc = scope_registry.get_service("outlook_mail")
        url, _ = ms_auth.build_authorization_url(
            flow=ms_auth.FLOW_CONNECT, user_id="u1", connect_scopes=svc.scopes,
        )
    from urllib.parse import urlparse, parse_qsl
    scope = dict(parse_qsl(urlparse(url).query))["scope"]
    assert "Mail.Read" in scope and "Mail.Send" in scope
    assert "Calendars.Read" not in scope  # incremental: only what was asked for
    assert "openid" in scope  # needed to identify the account
