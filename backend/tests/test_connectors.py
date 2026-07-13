import pytest

from app.integrations.core import scope_registry
from app.integrations.core.permission_policy import (
    ConfirmationRequiredError,
    MapsNotConfiguredError,
    MissingScopeError,
)
from app.models import AuditLog


class _Exec:
    def __init__(self, data):
        self._data = data

    def execute(self):
        return self._data


# ---------------- Gmail (read + audit redaction) ----------------
def test_gmail_search_reads_and_audits_without_body(app, make_user, connect_account, monkeypatch):
    from app.integrations.google.gmail_connector import GmailConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))

    class Messages:
        def list(self, **k):
            return _Exec({"messages": [{"id": "m1"}]})

        def get(self, **k):
            return _Exec({
                "id": "m1", "snippet": "TOP-SECRET-BODY",
                "payload": {"headers": [
                    {"name": "From", "value": "a@b.com"},
                    {"name": "Subject", "value": "Hello"},
                ]},
            })

    class Svc:
        def users(self):
            class U:
                def messages(_self):
                    return Messages()
            return U()

    monkeypatch.setattr(GmailConnector, "_service", lambda self: Svc())
    result = GmailConnector(user).execute_read_action("search_messages", {"query": "is:unread"})

    assert result["count"] == 1
    assert result["messages"][0]["subject"] == "Hello"

    log = AuditLog.objects(connector="gmail").first()
    assert log is not None
    assert log.action_name == "gmail.search_messages"
    assert "TOP-SECRET-BODY" not in (log.result_summary or "")


# ---------------- Gmail (per-action scope pre-flight) ----------------
def test_gmail_send_blocked_before_any_api_call_when_send_scope_missing(app, make_user, connect_account):
    """A Gmail connection granted only readonly (+compose) — e.g. the user
    unchecked the send box at consent, or connected before this scope was
    added — must be caught here, BEFORE ever calling Google, instead of the
    user composing a whole email only to hit a raw provider 403."""
    from app.integrations.google.gmail_connector import GmailConnector

    user = make_user()
    connect_account(user, [
        "https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/gmail.compose",
    ])

    def _must_not_be_called(self):
        raise AssertionError("Gmail API must not be reached when the send scope is missing")

    connector = GmailConnector(user)
    connector._service = _must_not_be_called.__get__(connector)

    with pytest.raises(MissingScopeError) as excinfo:
        connector.execute_approved_action("send_message", {"to": "a@b.com", "subject": "hi", "body": "hi"}, confirmed=True)
    assert "permission" in str(excinfo.value).lower()


def test_gmail_create_draft_blocked_when_compose_scope_missing(app, make_user, connect_account):
    from app.integrations.google.gmail_connector import GmailConnector

    user = make_user()
    connect_account(user, ["https://www.googleapis.com/auth/gmail.readonly"])
    connector = GmailConnector(user)

    with pytest.raises(MissingScopeError):
        connector.prepare_write_action("create_draft", {"to": "a@b.com", "subject": "hi", "body": "hi"})


def test_gmail_read_action_unaffected_by_missing_write_scopes(app, make_user, connect_account, monkeypatch):
    """Read actions have no `scopes` override on their capability, so a
    readonly-only connection must keep working exactly as before — the
    per-action check must never block strictly-read usage."""
    from app.integrations.google.gmail_connector import GmailConnector

    user = make_user()
    connect_account(user, ["https://www.googleapis.com/auth/gmail.readonly"])

    class Svc:
        def users(self):
            class U:
                def messages(_self):
                    class M:
                        def list(self, **k):
                            return _Exec({"messages": []})
                    return M()
            return U()

    monkeypatch.setattr(GmailConnector, "_service", lambda self: Svc())
    result = GmailConnector(user).execute_read_action("search_messages", {"query": "is:unread"})
    assert result["count"] == 0


def test_google_403_insufficient_scope_becomes_friendly_missing_scope_error(app, make_user, connect_account, monkeypatch):
    """Safety net: even if a scope gap slips past the pre-flight check (e.g.
    a scope revoked externally after being granted), Google's raw 403 text
    must translate into an actionable reconnect message, not leak verbatim."""
    from googleapiclient.errors import HttpError
    from httplib2 import Response

    from app.integrations.google.gmail_connector import GmailConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("gmail"))

    def _raise(self):
        raise HttpError(
            Response({"status": "403", "reason": "Forbidden"}),
            b'{"error": {"message": "Request had insufficient authentication scopes."}}',
        )

    connector = GmailConnector(user)
    connector._service = _raise.__get__(connector)

    with pytest.raises(MissingScopeError) as excinfo:
        connector.execute_approved_action("send_message", {"to": "a@b.com", "subject": "hi", "body": "hi"}, confirmed=True)
    message = str(excinfo.value).lower()
    assert "insufficient authentication scopes" not in message
    assert "reconnect" in message or "permission" in message


# ---------------- Calendar (free/busy read) ----------------
def test_calendar_free_busy(app, make_user, connect_account, monkeypatch):
    from app.integrations.google.calendar_connector import CalendarConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))

    class Svc:
        def freebusy(self):
            class F:
                def query(_self, body=None):
                    return _Exec({"calendars": {"primary": {"busy": [{"start": "s", "end": "e"}]}}})
            return F()

    monkeypatch.setattr(CalendarConnector, "_service", lambda self: Svc())
    res = CalendarConnector(user).execute_read_action(
        "find_free_time", {"time_min": "2026-06-24T09:00:00Z", "time_max": "2026-06-24T17:00:00Z"}
    )
    assert "busy" in res and "primary" in res["busy"]


# ---------------- Calendar create event (preview + approval) ----------------
def test_create_event_preview_and_approval(app, make_user, connect_account, monkeypatch):
    from app.integrations.google.calendar_connector import CalendarConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    conn = CalendarConnector(user)
    params = {"title": "Sync", "start": "2026-06-24T09:00:00Z", "end": "2026-06-24T09:30:00Z"}

    class Svc:
        def events(self):
            class E:
                def insert(_self, **k):
                    return _Exec({"id": "evt1", "htmlLink": "http://x", "hangoutLink": None})
            return E()

        def freebusy(self):
            class F:
                def query(_self, **k):
                    return _Exec({"calendars": {"primary": {"busy": []}}})
            return F()

    # The preview now runs a (best-effort) conflict check, which needs a real
    # API client -- mock it before the preview too, not just before execute,
    # so this never attempts a live token refresh with fixture-dummy creds.
    monkeypatch.setattr(CalendarConnector, "_service", lambda self: Svc())

    preview = conn.prepare_write_action("create_event", params)
    assert preview["requires_confirmation"] is True
    assert preview["preview"]["conflicts"] == []

    with pytest.raises(ConfirmationRequiredError):
        conn.execute_approved_action("create_event", params, confirmed=False)

    res = conn.execute_approved_action("create_event", params, confirmed=True)
    assert res["status"] == "created" and res["event_id"] == "evt1"


# ---------------- Tasks create (preview + approval) ----------------
def test_create_task_preview_and_approval(app, make_user, connect_account, monkeypatch):
    from app.integrations.google.tasks_connector import TasksConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("tasks"))
    conn = TasksConnector(user)

    preview = conn.prepare_write_action("create_task", {"title": "Buy milk"})
    assert preview["requires_confirmation"] is True

    class Svc:
        def tasks(self):
            class T:
                def insert(_self, tasklist=None, body=None):
                    return _Exec({"id": "t1", "title": body["title"]})
            return T()

    monkeypatch.setattr(TasksConnector, "_service", lambda self: Svc())
    res = conn.execute_approved_action("create_task", {"title": "Buy milk"}, confirmed=True)
    assert res["status"] == "created" and res["task_id"] == "t1"


# ---------------- Meet (creates link, requires approval) ----------------
def test_meet_requires_approval(app, make_user, connect_account, monkeypatch):
    from app.integrations.google.meet_connector import MeetConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("meet"))
    conn = MeetConnector(user)
    params = {"title": "Standup", "start": "2026-06-24T09:00:00Z", "end": "2026-06-24T09:15:00Z"}

    with pytest.raises(ConfirmationRequiredError):
        conn.execute_approved_action("create_meeting", params, confirmed=False)

    class Svc:
        def events(self):
            class E:
                def insert(_self, **k):
                    return _Exec({"id": "e1", "hangoutLink": "https://meet.google.com/abc",
                                  "htmlLink": "http://x", "start": {}, "end": {}, "attendees": []})
            return E()

    monkeypatch.setattr(MeetConnector, "_service", lambda self: Svc())
    res = conn.execute_approved_action("create_meeting", params, confirmed=True)
    assert res["meeting_url"] == "https://meet.google.com/abc"


# ---------------- Maps (api key configured / not configured) ----------------
def test_maps_search_with_api_key(app, make_user, monkeypatch):
    import app.integrations.google.maps_connector as mc
    from app.integrations.google.maps_connector import MapsConnector

    user = make_user()

    class Resp:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"places": [{"id": "p1", "displayName": {"text": "Cafe"},
                                "formattedAddress": "Main St", "location": {}, "rating": 4.5}]}

    monkeypatch.setattr(mc.requests, "post", lambda *a, **k: Resp())
    res = MapsConnector(user).execute_read_action("search_places", {"query": "cafe"})
    assert res["count"] == 1 and res["places"][0]["name"] == "Cafe"


def test_maps_directions_payload_not_wrapped_in_waypoint(app, make_user, monkeypatch):
    """computeRoutes wants origin/destination as Waypoint objects directly.

    Wrapping them under a "waypoint" key made Google return 400 INVALID_ARGUMENT
    (surfaced to users as "could not reach Google"). Lock the correct shape in.
    """
    import app.integrations.google.maps_connector as mc
    from app.integrations.google.maps_connector import MapsConnector

    user = make_user()
    captured = {}

    class Resp:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"routes": [{"distanceMeters": 13070, "duration": "2321s",
                                "polyline": {"encodedPolyline": "abc"}}]}

    def fake_post(url, **kwargs):
        captured["url"] = url
        captured["json"] = kwargs.get("json")
        return Resp()

    monkeypatch.setattr(mc.requests, "post", fake_post)
    res = MapsConnector(user).execute_read_action(
        "get_directions", {"origin": "Bangalore", "destination": "Hebbal"})

    assert res["distance_km"] == 13.07
    body = captured["json"]
    # origin/destination must be Waypoint objects directly, NOT {"waypoint": ...}.
    assert body["origin"] == {"address": "Bangalore"}
    assert body["destination"] == {"address": "Hebbal"}
    assert "waypoint" not in body["origin"] and "waypoint" not in body["destination"]


def test_maps_upstream_http_error_surfaces_google_message(app, make_user, monkeypatch):
    """A 4xx from Google must surface its real message, not the generic
    'could not reach Google' (which is reserved for no-response failures)."""
    import app.integrations.google.maps_connector as mc
    from app.integrations.google.maps_connector import MapsConnector
    from app.integrations.core.permission_policy import UpstreamServiceError

    user = make_user()

    class Resp:
        status_code = 403

        def raise_for_status(self):
            err = mc.requests.exceptions.HTTPError("403")
            err.response = self
            raise err

        def json(self):
            return {"error": {"code": 403, "message": "This API method requires billing."}}

    monkeypatch.setattr(mc.requests, "post", lambda *a, **k: Resp())
    with pytest.raises(UpstreamServiceError) as exc:
        MapsConnector(user).execute_read_action(
            "get_directions", {"origin": "A", "destination": "B"})
    assert "billing" in str(exc.value).lower()
    assert "could not reach" not in str(exc.value).lower()


def test_maps_not_configured(app, make_user, monkeypatch):
    from app.integrations.google.maps_connector import MapsConnector

    user = make_user()
    monkeypatch.setitem(app.config, "GOOGLE_MAPS_API_KEY", "")
    with pytest.raises(MapsNotConfiguredError):
        MapsConnector(user).execute_read_action("search_places", {"query": "cafe"})
