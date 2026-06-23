from app.integrations.core import scope_registry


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
    class Svc:
        def events(self):
            class E:
                def insert(_self, **k):
                    return _Exec({"id": "evt9", "htmlLink": "http://x", "hangoutLink": None})
            return E()

    monkeypatch.setattr(CalendarConnector, "_service", lambda self: Svc())
    r2 = client.post("/api/automation/approve",
                     json={"tool": "calendar_create_event", "params": params},
                     headers=auth_headers(user))
    body2 = r2.get_json()
    assert body2["executed"] is True
    assert body2["result"]["event_id"] == "evt9"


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
