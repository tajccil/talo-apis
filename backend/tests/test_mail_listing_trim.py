""""What are my mails" gets a clean {from, subject}-only shape at /execute,
tagged so the frontend renders a structured list instead of a truncated
prose sentence (US: strict JSON contract for mail listing, no HTML/body/
snippet/id/date unless the user asks for more)."""
from __future__ import annotations

from app.integrations.core import scope_registry


class _Exec:
    def __init__(self, data):
        self._data = data

    def execute(self):
        return self._data


def _connect_gmail(connect_account, user):
    connect_account(user, scope_registry.scopes_for("gmail"))


def _mock_gmail_service(monkeypatch, messages):
    from app.integrations.google.gmail_connector import GmailConnector

    class Messages:
        def list(self, **k):
            return _Exec({"messages": [{"id": m["id"]} for m in messages]})

        def get(self, **k):
            msg_id = k["id"]
            m = next(x for x in messages if x["id"] == msg_id)
            return _Exec({
                "id": msg_id, "snippet": m.get("snippet", ""),
                "payload": {"headers": [
                    {"name": "From", "value": m["from"]},
                    {"name": "Subject", "value": m["subject"]},
                    {"name": "To", "value": "me@example.com"},
                    {"name": "Date", "value": "Mon, 1 Jul 2026 10:00:00 +0000"},
                ]},
            })

    class Svc:
        def users(self):
            class U:
                def messages(_self):
                    return Messages()
            return U()

    monkeypatch.setattr(GmailConnector, "_service", lambda self: Svc())


def test_broad_listing_marker_trims_to_from_and_subject_only(
    client, app, make_user, auth_headers, connect_account, monkeypatch,
):
    user = make_user()
    _connect_gmail(connect_account, user)
    _mock_gmail_service(monkeypatch, [
        {"id": "m1", "from": "Ann <ann@x.com>", "subject": "Hello", "snippet": "top secret body"},
        {"id": "m2", "from": "Bob <bob@x.com>", "subject": "Re: Hello", "snippet": "more secret body"},
    ])

    r = client.post(
        "/api/automation/execute",
        json={"tool": "gmail_search_messages",
              "params": {"query": "in:inbox", "_mail_list_trim": True}},
        headers=auth_headers(user),
    )
    body = r.get_json()
    assert body["result"]["display"] == "mail_list"
    assert body["result"]["messages"] == [
        {"from": "Ann <ann@x.com>", "subject": "Hello"},
        {"from": "Bob <bob@x.com>", "subject": "Re: Hello"},
    ]
    # Nothing else (id/thread_id/snippet/to/date) leaks through.
    for m in body["result"]["messages"]:
        assert set(m.keys()) == {"from", "subject"}


def test_narrower_search_without_the_marker_keeps_the_richer_shape(
    client, app, make_user, auth_headers, connect_account, monkeypatch,
):
    user = make_user()
    _connect_gmail(connect_account, user)
    _mock_gmail_service(monkeypatch, [
        {"id": "m1", "from": "Ann <ann@x.com>", "subject": "Invoice #1", "snippet": "the invoice"},
    ])

    r = client.post(
        "/api/automation/execute",
        json={"tool": "gmail_search_messages", "params": {"query": 'from:"Ann"'}},
        headers=auth_headers(user),
    )
    body = r.get_json()
    assert "display" not in body["result"]
    assert body["result"]["messages"][0]["snippet"] == "the invoice"
    assert body["result"]["messages"][0]["id"] == "m1"


def test_marker_is_popped_and_never_reaches_the_connector(
    client, app, make_user, auth_headers, connect_account, monkeypatch,
):
    """The internal `_mail_list_trim` key must never leak into the real
    Gmail search query/params."""
    user = make_user()
    _connect_gmail(connect_account, user)
    _mock_gmail_service(monkeypatch, [])

    captured = {}
    from app.integrations.google.gmail_connector import GmailConnector
    original = GmailConnector.read_search_messages

    def spy(self, params):
        captured.update(params)
        return original(self, params)

    monkeypatch.setattr(GmailConnector, "read_search_messages", spy)

    r = client.post(
        "/api/automation/execute",
        json={"tool": "gmail_search_messages",
              "params": {"query": "in:inbox", "_mail_list_trim": True}},
        headers=auth_headers(user),
    )
    assert r.status_code == 200
    assert "_mail_list_trim" not in captured
