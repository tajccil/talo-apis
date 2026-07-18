from app.integrations.core import scope_registry
from app.automation import clarifier


class _Exec:
    def __init__(self, data):
        self._data = data

    def execute(self):
        return self._data


def test_interpret_suggests_tool(client, app, make_user, auth_headers):
    user = make_user()
    r = client.post("/api/automation/interpret",
                    json={"instruction": "find my unread emails"}, headers=auth_headers(user))
    tools = [s["tool"] for s in r.get_json()["suggestions"]]
    assert "gmail_list_unread" in tools


def test_interpret_asks_for_missing_meeting_details(client, app, make_user, auth_headers):
    user = make_user()
    r = client.post(
        "/api/automation/interpret",
        json={"instruction": "I have a meeting with Taj tomorrow, schedule it and send the email"},
        headers=auth_headers(user),
    )
    suggestions = r.get_json()["suggestions"]
    meeting = next(s for s in suggestions if s["tool"] == "meet_create_meeting")
    assert meeting["clarification"]["complete"] is False
    assert {"start", "end", "attendees"} <= set(meeting["clarification"]["missing_fields"])


def test_interpret_suggests_send_email_with_no_clarification_since_gmail_is_read_only(
    client, app, make_user, auth_headers,
):
    """The deterministic router still classifies "send an email" as
    gmail_send_message (it's provider-agnostic -- see
    collect_service._route_by_connection for where Outlook Mail's independently
    derived twin actually gets chosen at execution time), but Gmail itself has
    no send capability any more (read-only), so tool_registry.get_spec returns
    None for it and /interpret correctly omits mode/connected/clarification
    for this suggestion rather than fabricating them for a tool that can't
    execute."""
    user = make_user()
    r = client.post(
        "/api/automation/interpret",
        json={"instruction": "send an email about the deployment"},
        headers=auth_headers(user),
    )
    suggestions = r.get_json()["suggestions"]
    email = next(s for s in suggestions if s["tool"] == "gmail_send_message")
    assert "clarification" not in email
    assert "mode" not in email


def test_interpret_suggests_weather_tool(client, app, make_user, auth_headers):
    user = make_user()
    r = client.post("/api/automation/interpret",
                    json={"instruction": "what's the weather today"}, headers=auth_headers(user))
    tools = [s["tool"] for s in r.get_json()["suggestions"]]
    assert "weather_current" in tools


def test_interpret_suggests_maps_tool(client, app, make_user, auth_headers):
    user = make_user()
    r = client.post("/api/automation/interpret",
                    json={"instruction": "restaurants near me"}, headers=auth_headers(user))
    tools = [s["tool"] for s in r.get_json()["suggestions"]]
    assert "maps_search_places" in tools


def test_clarifier_asks_for_time_when_instruction_only_says_tomorrow():
    result = clarifier.describe(
        "meet_create_meeting",
        {
            "title": "Deployment meeting",
            "start": "2026-06-24T09:00:00",
            "end": "2026-06-24T09:30:00",
            "attendees": ["taj@example.com"],
        },
        "I have a meeting with Taj tomorrow; schedule it",
    )
    assert {"start", "end"} <= set(result["missing_fields"])


def test_clarifier_asks_for_attendee_email_when_only_name_is_known():
    result = clarifier.describe(
        "calendar_create_event",
        {
            "title": "Meeting with Talo",
            "start": "2026-06-24T09:00:00",
            "end": "2026-06-24T10:00:00",
            "attendees": ["talo"],
        },
        "I need to add a calendar tomorrow, I have a meeting with Talo",
    )
    assert "attendees" in result["missing_fields"]


def test_tools_catalog_lists_modes(client, app, make_user, auth_headers):
    user = make_user()
    r = client.get("/api/automation/tools", headers=auth_headers(user))
    tools = {t["name"]: t for t in r.get_json()["tools"]}
    assert tools["gmail_search_messages"]["mode"] == "read"
    assert tools["calendar_create_event"]["requires_confirmation"] is True


def test_execute_read_tool(client, app, make_user, auth_headers, monkeypatch):
    import app.integrations.google.maps_connector as mc

    user = make_user()

    class Resp:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"places": [{"id": "p1", "displayName": {"text": "Cafe"}, "formattedAddress": "St"}]}

    monkeypatch.setattr(mc.requests, "post", lambda *a, **k: Resp())
    r = client.post("/api/automation/execute",
                    json={"tool": "maps_search_places", "params": {"query": "cafe"}},
                    headers=auth_headers(user))
    body = r.get_json()
    assert body["mode"] == "read"
    assert body["result"]["count"] == 1


def test_execute_write_returns_preview_then_approve(client, app, make_user, auth_headers, connect_account, monkeypatch):
    from app.integrations.google.calendar_connector import CalendarConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    params = {"title": "Sync", "start": "2026-06-24T09:00:00Z", "end": "2026-06-24T09:30:00Z"}

    # The preview runs a (best-effort) conflict check, which needs a real API
    # client -- mock it before the first (preview) request too, not just
    # before approve, so this never attempts a live token refresh with
    # fixture-dummy creds.
    class Svc:
        def events(self):
            class E:
                def insert(_self, **k):
                    return _Exec({"id": "evt9", "htmlLink": "http://x", "hangoutLink": None})
            return E()

        def freebusy(self):
            class F:
                def query(_self, **k):
                    return _Exec({"calendars": {"primary": {"busy": []}}})
            return F()

    monkeypatch.setattr(CalendarConnector, "_service", lambda self: Svc())

    # execute -> preview, NOT executed
    r = client.post("/api/automation/execute",
                    json={"tool": "calendar_create_event", "params": params},
                    headers=auth_headers(user))
    body = r.get_json()
    assert body["mode"] == "write"
    assert body["requires_confirmation"] is True
    assert not body.get("executed")
    assert "preview" in body

    # approve -> executes
    r2 = client.post("/api/automation/approve",
                     json={"tool": "calendar_create_event", "params": params},
                     headers=auth_headers(user))
    body2 = r2.get_json()
    assert body2["executed"] is True
    assert body2["result"]["event_id"] == "evt9"
    # /approve must enrich its response with `chat_state` exactly like /execute
    # does — a write is precisely the case whose pending intent must clear so
    # the next unrelated message doesn't silently re-run this same action
    # (see calendar_flow.enrich_execute_response: "no pending intent" after a
    # create — only calendar_context/memory carries forward).
    assert "chat_state" in body2
    assert "intent" not in body2["chat_state"]
    assert "collected" not in body2["chat_state"]
    assert body2["chat_state"]["calendar_context"]["last_created_event"]["id"] == "evt9"

    # The bug this guards against: carrying the ORIGINAL /collect `data.state`
    # (still describing the now-executed create) into the next turn let a
    # vague, unrelated follow-up that happens to re-match the same tool
    # silently reuse the finished action's fields and re-create a duplicate
    # event with no question asked. Carrying the corrected `chat_state`
    # instead (what the frontend now does) must NOT reuse "Sync"/these times —
    # a bare follow-up naming only a new time must come back incomplete,
    # asking for a title, not silently re-completing.
    r3 = client.post("/api/automation/collect",
                     json={"message": "schedule it at 6", "state": body2["chat_state"]},
                     headers=auth_headers(user))
    body3 = r3.get_json()
    assert body3["intent"] == "create_calendar_event"
    assert body3.get("collected", {}).get("title") != "Sync"
    assert body3["complete"] is False


def test_approve_google_api_error_returns_json_not_500(client, app, make_user, auth_headers, connect_account, monkeypatch):
    from googleapiclient.errors import HttpError
    from httplib2 import Response

    from app.integrations.google.calendar_connector import CalendarConnector

    user = make_user()
    connect_account(user, scope_registry.scopes_for("calendar"))
    params = {"title": "Sync", "start": "2026-06-24T09:00:00Z", "end": "2026-06-24T09:30:00Z"}

    class BrokenExec:
        def execute(self):
            raise HttpError(
                Response({"status": "403", "reason": "Forbidden"}),
                b'{"error":{"message":"Calendar API has not been enabled for this project."}}',
            )

    class Svc:
        def events(self):
            class E:
                def insert(_self, **k):
                    return BrokenExec()
            return E()

    monkeypatch.setattr(CalendarConnector, "_service", lambda self: Svc())
    response = client.post(
        "/api/automation/approve",
        json={"tool": "calendar_create_event", "params": params},
        headers=auth_headers(user),
    )

    body = response.get_json()
    assert response.status_code == 502
    assert body["error"] == "upstream_service_error"
    assert "Calendar API has not been enabled" in body["message"]


def test_workflow_crud(client, app, make_user, auth_headers):
    user = make_user()
    created = client.post("/api/automation/workflows",
                          json={"name": "Morning digest", "natural_language_goal": "summarize unread"},
                          headers=auth_headers(user)).get_json()["workflow"]
    assert created["name"] == "Morning digest"

    listed = client.get("/api/automation/workflows", headers=auth_headers(user)).get_json()["workflows"]
    assert any(w["id"] == created["id"] for w in listed)

    client.delete(f"/api/automation/workflows/{created['id']}", headers=auth_headers(user))
    listed_after = client.get("/api/automation/workflows", headers=auth_headers(user)).get_json()["workflows"]
    assert all(w["id"] != created["id"] for w in listed_after)
