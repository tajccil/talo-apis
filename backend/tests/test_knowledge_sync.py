"""Phase 2 — background knowledge sync: normalizers, extraction fallback, the
two-phase ingest pipeline, the generic delta driver's cursor state machine
(incl. @removed / 410 / 429), source discovery, and the Beat dispatcher gate.

All offline: no live Graph/Gemini/Qdrant. The delta driver takes an injected
fake GraphClient; the extractor runs its deterministic fallback (LLM disabled in
TestConfig).
"""
from __future__ import annotations

import types

import pytest
import requests

from app.automation import knowledge_extractor
from app.integrations.core import scope_registry
from app.integrations.microsoft import sync_normalizers
from app.integrations.sync import delta_driver, discovery
from app.models.connected_account import ConnectedAccount
from app.models.knowledge_item import KnowledgeItem
from app.models.sync_state import PHASE_BACKFILL, PHASE_DELTA, STATUS_THROTTLED, SyncState
from app.services import knowledge_ingest_service as ingest
from app.tasks import sync_tasks


# ---------- normalizers ----------

def test_normalize_message_keeps_structured_participants():
    raw = {
        "id": "m1", "@odata.etag": "W/etag", "subject": "API docs",
        "from": {"emailAddress": {"name": "Sarah", "address": "SARAH@x.com"}},
        "toRecipients": [{"emailAddress": {"name": "Me", "address": "me@x.com"}}],
        "ccRecipients": [{"emailAddress": {"address": "boss@x.com"}}],
        "bodyPreview": "please send the docs by Friday",
        "receivedDateTime": "2026-07-16T10:00:00Z", "isRead": False, "importance": "high",
    }
    n = sync_normalizers.normalize_message(raw)
    assert n["source_id"] == "m1"
    assert n["item_type"] == "email"
    assert n["raw"]["from"] == {"name": "Sarah", "email": "sarah@x.com"}  # lowercased
    assert n["raw"]["to"] == [{"name": "Me", "email": "me@x.com"}]
    assert n["raw"]["cc"][0]["email"] == "boss@x.com"
    assert "API docs" in n["text"] and "Friday" in n["text"]


def test_normalize_event_and_contact_and_task_and_page():
    ev = sync_normalizers.normalize_event({
        "id": "e1", "subject": "Standup", "start": {"dateTime": "2026-07-17T09:00:00"},
        "end": {"dateTime": "2026-07-17T09:15:00"}, "location": {"displayName": "Room 1"},
        "organizer": {"emailAddress": {"name": "Lead", "address": "lead@x.com"}},
        "attendees": [{"emailAddress": {"name": "Sarah", "address": "sarah@x.com"}}],
        "recurrence": {"pattern": {}}, "type": "seriesMaster",
    })
    assert ev["item_type"] == "event" and ev["raw"]["is_recurring"] is True
    assert ev["raw"]["attendees"][0]["email"] == "sarah@x.com"

    c = sync_normalizers.normalize_contact({
        "id": "c1", "displayName": "Sarah Lee", "givenName": "Sarah",
        "emailAddresses": [{"address": "Sarah@x.com"}], "companyName": "Acme", "jobTitle": "PM",
    })
    assert c["raw"]["self"] == {"name": "Sarah Lee", "email": "sarah@x.com"}
    assert c["raw"]["emails"] == ["sarah@x.com"]

    t = sync_normalizers.normalize_task({
        "id": "t1", "title": "Ship API", "status": "notStarted",
        "dueDateTime": {"dateTime": "2026-07-18T00:00:00"}, "_list_id": "L1",
    })
    assert t["item_type"] == "task" and t["raw"]["list_id"] == "L1" and t["raw"]["is_completed"] is False

    p = sync_normalizers.normalize_page({
        "id": "p1", "title": "Meeting notes",
        "links": {"oneNoteWebUrl": {"href": "https://onenote/p1"}},
        "lastModifiedDateTime": "2026-07-16T12:00:00Z",
    })
    assert p["item_type"] == "note" and p["raw"]["web_url"] == "https://onenote/p1"


# ---------- extractor deterministic fallback ----------

def test_extractor_fallback_without_llm(app):
    """LLM disabled (TestConfig): people come from structured participants, dates
    via regex, priority from Graph importance."""
    normalized = sync_normalizers.normalize_message({
        "id": "m1", "subject": "Plan", "from": {"emailAddress": {"address": "sarah@x.com"}},
        "toRecipients": [{"emailAddress": {"address": "me@x.com"}}],
        "bodyPreview": "deadline is 2026-07-20 please", "receivedDateTime": "2026-07-16T10:00:00Z",
        "importance": "high",
    })
    fields = knowledge_extractor.extract_knowledge(app.config, "email", normalized)
    assert fields["priority"] == "high"
    assert "sarah@x.com" in fields["people"]
    assert "2026-07-20" in fields["dates"]


# ---------- ingest pipeline ----------

def _msg(mid="m1", subject="Hi", preview="body"):
    return sync_normalizers.normalize_message({
        "id": mid, "subject": subject, "from": {"emailAddress": {"address": "s@x.com"}},
        "toRecipients": [], "bodyPreview": preview, "receivedDateTime": "2026-07-16T10:00:00Z",
    })


def test_persist_item_idempotent_on_unchanged_hash(app, make_user):
    user = make_user()
    item1, changed1 = ingest.persist_item(str(user.id), "outlook_mail", "email", _msg())
    assert changed1 is True and item1 is not None
    # Same content again -> no-op (delta redelivery fast path).
    item2, changed2 = ingest.persist_item(str(user.id), "outlook_mail", "email", _msg())
    assert changed2 is False
    assert KnowledgeItem.objects(user_id=str(user.id)).count() == 1
    # Changed content -> re-persist + reset enrichment.
    item3, changed3 = ingest.persist_item(str(user.id), "outlook_mail", "email", _msg(preview="NEW"))
    assert changed3 is True and item3.enriched is False
    assert KnowledgeItem.objects(user_id=str(user.id)).count() == 1  # updated in place, not duplicated


def test_enrich_item_sets_fields_without_llm(app, make_user):
    user = make_user()
    item, _ = ingest.persist_item(str(user.id), "outlook_mail", "email", _msg(preview="do X"))
    ingest.enrich_item(app.config, item)
    item.reload()
    assert item.enriched is True
    assert item.embedded is False  # no GEMINI_API_KEY in tests -> no embedding
    assert item.summary  # deterministic fallback populated a summary


def test_remove_item_soft_deletes(app, make_user):
    user = make_user()
    item, _ = ingest.persist_item(str(user.id), "outlook_mail", "email", _msg())
    assert ingest.remove_item(str(user.id), "outlook_mail", "m1") is True
    item.reload()
    assert item.is_deleted is True
    assert ingest.remove_item(str(user.id), "outlook_mail", "missing") is False


# ---------- delta driver ----------

class _FakeClient:
    def __init__(self, pages):
        self._pages = list(pages)
        self.calls = []

    def get(self, url, params=None, headers=None):
        self.calls.append(url)
        if not self._pages:
            return {"value": []}
        page = self._pages.pop(0)
        if isinstance(page, Exception):
            raise page
        return page


def _http_error(status, headers=None):
    resp = types.SimpleNamespace(status_code=status, headers=headers or {})
    err = requests.HTTPError("boom")
    err.response = resp
    return err


def test_delta_driver_paging_and_deltalink(app, make_user):
    user = make_user()
    pages = [
        {"value": [
            {"id": "m1", "subject": "A", "from": {"emailAddress": {"address": "a@x.com"}},
             "bodyPreview": "one", "receivedDateTime": "2026-07-16T10:00:00Z"}],
         "@odata.nextLink": "https://graph/next1"},
        {"value": [
            {"id": "m2", "subject": "B", "from": {"emailAddress": {"address": "b@x.com"}},
             "bodyPreview": "two", "receivedDateTime": "2026-07-16T11:00:00Z"}],
         "@odata.deltaLink": "https://graph/delta1"},
    ]
    result = delta_driver.run_source(
        user, "outlook_mail", "messages", config=app.config, client=_FakeClient(pages), page_cap=10
    )
    assert result["upserted"] == 2
    assert KnowledgeItem.objects(user_id=str(user.id), source="outlook_mail").count() == 2
    state = SyncState.objects(user_id=str(user.id), service_key="outlook_mail", resource="messages").first()
    assert state.phase == PHASE_DELTA
    assert state.cursor == "https://graph/delta1"


def test_delta_driver_handles_removed_marker(app, make_user):
    user = make_user()
    # First establish m1.
    ingest.persist_item(str(user.id), "outlook_mail", "email", _msg(mid="m1"))
    pages = [{"value": [{"id": "m1", "@removed": {"reason": "deleted"}}], "@odata.deltaLink": "d2"}]
    result = delta_driver.run_source(
        user, "outlook_mail", "messages", config=app.config, client=_FakeClient(pages), page_cap=5
    )
    assert result["removed"] == 1
    assert KnowledgeItem.objects(user_id=str(user.id), source_id="m1").first().is_deleted is True


def test_delta_driver_410_triggers_full_resync(app, make_user):
    user = make_user()
    state = delta_driver.get_or_create_state(str(user.id), "outlook_mail", "messages")
    state.cursor = "https://graph/oldDelta"
    state.phase = PHASE_DELTA
    state.save()
    delta_driver.run_source(
        user, "outlook_mail", "messages", config=app.config,
        client=_FakeClient([_http_error(410)]), page_cap=5,
    )
    state.reload()
    assert state.cursor is None
    assert state.phase == PHASE_BACKFILL


def test_delta_driver_429_sets_throttled(app, make_user):
    user = make_user()
    delta_driver.run_source(
        user, "outlook_mail", "messages", config=app.config,
        client=_FakeClient([_http_error(429, {"Retry-After": "120"})]), page_cap=5,
    )
    state = SyncState.objects(user_id=str(user.id), service_key="outlook_mail", resource="messages").first()
    assert state.status == STATUS_THROTTLED
    assert state.next_run_at is not None


# ---------- discovery + dispatcher gate ----------

def _connect_ms(user, service_key):
    account = ConnectedAccount(
        user_id=str(user.id), provider="microsoft", provider_account_id=f"ms-{user.id}",
        granted_scopes=list(scope_registry.required_scopes_for(service_key)),
        connection_status="active", encrypted_refresh_token="x",
    )
    account.save()
    return account


def test_eligible_sources_reflects_connected_services(app, make_user):
    user = make_user()
    assert discovery.eligible_sources(user) == []
    _connect_ms(user, "outlook_mail")
    sources = discovery.eligible_sources(user)
    assert ("outlook_mail", "messages") in sources


def test_enqueue_due_syncs_disabled_by_default(app):
    # KNOWLEDGE_SYNC_ENABLED is False in TestConfig -> dispatcher is a no-op.
    assert sync_tasks.enqueue_due_syncs()["enqueued"] == 0


def test_enqueue_due_syncs_enqueues_when_enabled(app, make_user, monkeypatch):
    user = make_user()
    _connect_ms(user, "outlook_mail")
    app.config["KNOWLEDGE_SYNC_ENABLED"] = True
    calls = []
    from app.tasks import sync_queue
    monkeypatch.setattr(sync_queue, "enqueue_source_sync", lambda *a: calls.append(a))
    try:
        out = sync_tasks.enqueue_due_syncs()
    finally:
        app.config["KNOWLEDGE_SYNC_ENABLED"] = False
    assert out["enqueued"] >= 1
    assert any(c[1] == "outlook_mail" for c in calls)
