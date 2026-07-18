"""Thread reading -- the whole conversation (replies, quoted messages), not
just the newest message (US: "read entire threads")."""
from __future__ import annotations

import base64

import pytest

from app.integrations.core import scope_registry
from app.integrations.core.permission_policy import IntegrationError


class _Exec:
    def __init__(self, data):
        self._data = data

    def execute(self):
        return self._data


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii")


def _plain_msg(mid, from_, subject, body_text, thread_id="t1"):
    return {
        "id": mid, "threadId": thread_id,
        "snippet": body_text[:50],
        "payload": {
            "headers": [
                {"name": "From", "value": from_},
                {"name": "Subject", "value": subject},
                {"name": "Date", "value": "Mon, 1 Jul 2026 10:00:00 +0000"},
            ],
            "mimeType": "text/plain",
            "body": {"data": _b64(body_text)},
        },
    }


class _Threads:
    def __init__(self, thread):
        self._thread = thread

    def get(self, **k):
        assert k["userId"] == "me" and k["format"] == "full"
        return _Exec(self._thread)


class _Svc:
    def __init__(self, thread):
        self._thread = thread

    def users(self):
        thread = self._thread

        class U:
            def threads(_self):
                return _Threads(thread)
        return U()


def test_read_thread_returns_every_message_with_quoted_replies(app, make_user, connect_account, monkeypatch):
    from app.integrations.google.gmail_connector import GmailConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))

    thread = {
        "id": "t1",
        "messages": [
            _plain_msg("m1", "taj@acme.com", "Project update", "Here is the update you asked for."),
            _plain_msg(
                "m2", "me@acme.com", "Re: Project update",
                "Thanks!\n\nOn Mon, Taj wrote:\n> Here is the update you asked for.",
            ),
        ],
    }
    monkeypatch.setattr(GmailConnector, "_service", lambda self: _Svc(thread))

    result = GmailConnector(user).execute_read_action("read_thread", {"thread_id": "t1"})

    assert result["thread_id"] == "t1"
    assert result["count"] == 2
    assert result["messages"][0]["from"] == "taj@acme.com"
    assert result["messages"][0]["body"] == "Here is the update you asked for."
    # The reply carries the quoted original inline -- reading the thread means
    # reading BOTH messages, not just the newest one.
    assert "On Mon, Taj wrote" in result["messages"][1]["body"]
    assert "Here is the update you asked for." in result["messages"][1]["body"]


def test_read_thread_requires_thread_id(app, make_user, connect_account):
    from app.integrations.google.gmail_connector import GmailConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))
    with pytest.raises(IntegrationError):
        GmailConnector(user).execute_read_action("read_thread", {})


def test_read_thread_includes_attachment_metadata_per_message(app, make_user, connect_account, monkeypatch):
    from app.integrations.google.gmail_connector import GmailConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))

    msg_with_attachment = {
        "id": "m1", "threadId": "t1", "snippet": "Please see attached.",
        "payload": {
            "headers": [
                {"name": "From", "value": "taj@acme.com"},
                {"name": "Subject", "value": "Resume"},
                {"name": "Date", "value": "Mon, 1 Jul 2026 10:00:00 +0000"},
            ],
            "mimeType": "multipart/mixed",
            "parts": [
                {"mimeType": "text/plain", "body": {"data": _b64("Please see attached.")}},
                {"mimeType": "application/pdf", "filename": "resume.pdf",
                 "body": {"attachmentId": "a1", "size": 1234}},
            ],
        },
    }
    thread = {"id": "t1", "messages": [msg_with_attachment]}
    monkeypatch.setattr(GmailConnector, "_service", lambda self: _Svc(thread))

    result = GmailConnector(user).execute_read_action("read_thread", {"thread_id": "t1"})
    assert result["messages"][0]["attachments"] == [
        {"attachment_id": "a1", "filename": "resume.pdf", "mime_type": "application/pdf", "size": 1234},
    ]
    assert result["messages"][0]["body"] == "Please see attached."


def test_read_thread_falls_back_to_html_when_no_plain_text_part(app, make_user, connect_account, monkeypatch):
    from app.integrations.google.gmail_connector import GmailConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))

    html_only = {
        "id": "m1", "threadId": "t1", "snippet": "hi",
        "payload": {
            "headers": [
                {"name": "From", "value": "taj@acme.com"},
                {"name": "Subject", "value": "Update"},
                {"name": "Date", "value": "Mon, 1 Jul 2026 10:00:00 +0000"},
            ],
            "mimeType": "text/html",
            "body": {"data": _b64("<p>Hello <b>there</b></p>")},
        },
    }
    thread = {"id": "t1", "messages": [html_only]}
    monkeypatch.setattr(GmailConnector, "_service", lambda self: _Svc(thread))

    result = GmailConnector(user).execute_read_action("read_thread", {"thread_id": "t1"})
    assert "Hello" in result["messages"][0]["body"]
    assert "there" in result["messages"][0]["body"]
    assert "<p>" not in result["messages"][0]["body"]
