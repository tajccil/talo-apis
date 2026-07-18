"""Google (Gmail + Calendar) knowledge sync — the same framework as Outlook via
the custom-fetch escape hatch. Offline: normalizers, source discovery over the
merged registry, and the delta driver's custom path end-to-end (with a
monkeypatched connector fetch so no live Google call is made).
"""
from __future__ import annotations

from app.integrations.core import scope_registry
from app.integrations.google import sync_normalizers as g
from app.integrations.google.calendar_connector import CalendarConnector
from app.integrations.google.gmail_connector import GmailConnector
from app.integrations.sync import delta_driver, discovery
from app.models.connected_account import ConnectedAccount
from app.models.knowledge_item import KnowledgeItem


def _connect_google(user, service_key):
    # One Google account per user; incremental OAuth merges scopes into it.
    scopes = list(scope_registry.required_scopes_for(service_key))
    a = ConnectedAccount.objects(user_id=str(user.id), provider="google").first()
    if a is not None:
        a.granted_scopes = sorted(set(a.granted_scopes or []) | set(scopes))
        a.save()
        return
    ConnectedAccount(
        user_id=str(user.id), provider="google", provider_account_id=f"g-{user.id}",
        granted_scopes=scopes, connection_status="active", encrypted_refresh_token="x",
    ).save()


# ---------- normalizers ----------

def test_gmail_normalizer_structured_participants():
    m = g.normalize_message({
        "id": "g1", "threadId": "t1", "snippet": "need the docs", "labelIds": ["UNREAD"],
        "internalDate": "1789000000000",
        "payload": {"headers": [
            {"name": "From", "value": "Sarah Lee <Sarah@x.com>"},
            {"name": "To", "value": "me@x.com"},
            {"name": "Cc", "value": "Bob <bob@y.com>, carol@z.com"},
            {"name": "Subject", "value": "API docs"},
        ]},
    })
    assert m["source_id"] == "g1" and m["item_type"] == "email"
    assert m["raw"]["from"] == {"name": "Sarah Lee", "email": "sarah@x.com"}  # lowercased
    assert m["raw"]["cc"][0]["email"] == "bob@y.com"
    assert m["raw"]["is_read"] is False


def test_gcal_normalizer():
    e = g.normalize_event({
        "id": "e1", "summary": "Standup", "start": {"dateTime": "2026-07-18T09:00:00Z"},
        "end": {"dateTime": "2026-07-18T09:15:00Z"},
        "attendees": [{"email": "Sarah@x.com", "displayName": "Sarah"}],
        "organizer": {"email": "lead@x.com"}, "recurrence": ["RRULE:FREQ=DAILY"],
    })
    assert e["item_type"] == "event"
    assert e["raw"]["attendees"] == [{"name": "Sarah", "email": "sarah@x.com"}]
    assert e["raw"]["is_recurring"] is True


# ---------- discovery over the merged registry ----------

def test_discovery_includes_google_when_connected(app, make_user):
    user = make_user()
    assert discovery.eligible_sources(user) == []
    _connect_google(user, "gmail")
    _connect_google(user, "calendar")
    sources = discovery.eligible_sources(user)
    assert ("gmail", "messages") in sources
    assert ("calendar", "events") in sources


# ---------- driver custom path end-to-end (offline) ----------

def test_google_calendar_custom_sync_persists(app, make_user, monkeypatch):
    user = make_user()
    _connect_google(user, "calendar")
    canned = [{
        "id": "ev-1", "summary": "Sync mtg", "start": {"dateTime": "2026-07-18T09:00:00Z"},
        "end": {"dateTime": "2026-07-18T09:30:00Z"},
        "attendees": [{"email": "sarah@x.com", "displayName": "Sarah"}],
    }]
    monkeypatch.setattr(CalendarConnector, "sync_fetch_page",
                        lambda self, cfg, cursor: (canned, None, "timestamp", True))
    res = delta_driver.run_source(user, "calendar", "events", config=app.config)
    assert res["upserted"] == 1
    item = KnowledgeItem.objects(user_id=str(user.id), source="calendar").first()
    assert item is not None and item.item_type == "event"
    assert item.raw["attendees"][0]["email"] == "sarah@x.com"


def test_run_source_never_raises_when_not_connected(app, make_user):
    # A source that isn't connected must be recorded as an error, not crash.
    user = make_user()  # no Google account connected
    res = delta_driver.run_source(user, "gmail", "messages", config=app.config)
    assert res["status"] == "error"
    assert "not connected" in (res.get("error") or "").lower()


def test_google_gmail_custom_sync_persists(app, make_user, monkeypatch):
    user = make_user()
    _connect_google(user, "gmail")
    canned = [{
        "id": "gm-1", "threadId": "t1", "snippet": "please review", "labelIds": ["UNREAD"],
        "internalDate": "1789000000000",
        "payload": {"headers": [
            {"name": "From", "value": "Sarah <sarah@x.com>"},
            {"name": "Subject", "value": "Review"},
        ]},
    }]
    monkeypatch.setattr(GmailConnector, "sync_fetch_page",
                        lambda self, cfg, cursor: (canned, None, "timestamp", True))
    res = delta_driver.run_source(user, "gmail", "messages", config=app.config)
    assert res["upserted"] == 1
    item = KnowledgeItem.objects(user_id=str(user.id), source="gmail").first()
    assert item.raw["from"]["email"] == "sarah@x.com"
