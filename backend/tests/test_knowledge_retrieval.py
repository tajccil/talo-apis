"""Phase 4 — unified retrieval + assistant answering.

Deterministic (LLM disabled in TestConfig): tests the routing decision, the
structured retrieval assembly, the prompt-builder knowledge block + backward
compatibility, the freshness gate, and the orchestrator wiring. The Gemini
answer generation itself isn't exercised (no key) — the branch is proven
reached and fed the right knowledge.
"""
from __future__ import annotations

from app.automation import collect_service, intent_router
from app.automation.orchestrator import task_planner
from app.integrations.microsoft import sync_normalizers
from app.services import (
    entity_linking_service as linking,
    freshness_service,
    knowledge_ingest_service as ingest,
    knowledge_retrieval_service,
    prompt_builder,
)


# ---------- routing ----------

def test_knowledge_query_match_precedence():
    assert intent_router.knowledge_query_match("what did Sarah ask me yesterday") is True
    assert intent_router.knowledge_query_match("show me everything about John") is True
    assert intent_router.knowledge_query_match("have I heard back from the vendor") is True
    # Latest cue -> live, not KB.
    assert intent_router.knowledge_query_match("any new emails from Sarah") is False
    # Actions never become recall.
    assert intent_router.knowledge_query_match("send an email to Sarah") is False
    assert intent_router.knowledge_query_match("cancel my meeting with John") is False


def test_detect_tool_emits_knowledge_query(app, monkeypatch):
    # The recall path is gated on KNOWLEDGE_SYNC_ENABLED — inert by default.
    monkeypatch.setitem(app.config, "KNOWLEDGE_SYNC_ENABLED", False)
    assert collect_service._detect_tool(app.config, "what did Sarah ask me yesterday") != "knowledge_query"
    # Enabled: recall routes to the knowledge base; actions never do.
    monkeypatch.setitem(app.config, "KNOWLEDGE_SYNC_ENABLED", True)
    assert collect_service._detect_tool(app.config, "what did Sarah ask me yesterday") == "knowledge_query"
    assert collect_service._detect_tool(app.config, "cancel my meeting with John") != "knowledge_query"


# ---------- retrieval assembly (structured, offline) ----------

def _seed_email(user, mid, sender, subject, preview):
    normalized = sync_normalizers.normalize_message({
        "id": mid, "subject": subject,
        "from": {"emailAddress": {"name": "Sarah", "address": sender}},
        "toRecipients": [{"emailAddress": {"address": "me@x.com"}}],
        "bodyPreview": preview, "receivedDateTime": "2026-07-16T10:00:00Z",
    })
    item, _ = ingest.persist_item(str(user.id), "outlook_mail", "email", normalized)
    # populate summary (fallback enrichment, no LLM) + link entities
    ingest.enrich_item(app_config(), item)
    linking.link_knowledge_item(item)
    return item


def app_config():
    from flask import current_app
    return current_app.config


def _inmemory_vector_service(dim=8):
    from qdrant_client import QdrantClient
    from qdrant_client.models import Distance, VectorParams
    from app.integrations.vector.qdrant_client import _VectorStore
    from app.services.vector_search_service import VectorSearchService
    client = QdrantClient(location=":memory:")
    client.create_collection("kb", vectors_config=VectorParams(size=dim, distance=Distance.COSINE))
    store = _VectorStore()
    store._client, store._collection, store._dimension = client, "kb", dim
    return VectorSearchService(store=store)


def test_embed_and_semantic_retrieval_end_to_end(app, make_user, monkeypatch):
    """Exercise the LLM/embedding half offline: enrich embeds to Qdrant, and the
    retrieval semantic branch reads it back (both skipped when the LLM is off)."""
    from app.services import embedding_service
    svc = _inmemory_vector_service(dim=8)
    monkeypatch.setattr("app.services.knowledge_ingest_service.vector_search_service", svc)
    monkeypatch.setattr("app.services.knowledge_retrieval_service.vector_search_service", svc)
    monkeypatch.setattr(embedding_service, "is_enabled", lambda cfg: True)
    monkeypatch.setattr(embedding_service, "embed_text",
                        lambda cfg, text, task_type=None: [1.0, 0, 0, 0, 0, 0, 0, 0])
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-key")

    user = make_user()
    normalized = sync_normalizers.normalize_message({
        "id": "m9", "subject": "Quarterly report", "from": {"emailAddress": {"address": "boss@x.com"}},
        "toRecipients": [{"emailAddress": {"address": "me@x.com"}}],
        "bodyPreview": "the numbers for Q3", "receivedDateTime": "2026-07-16T10:00:00Z",
    })
    item, _ = ingest.persist_item(str(user.id), "outlook_mail", "email", normalized)
    ingest.enrich_item(app.config, item)
    item.reload()
    assert item.embedded is True and item.embedding_point_id  # embed → Qdrant upsert ran

    # A query with no person name -> structured empty -> exercises the SEMANTIC branch.
    result = knowledge_retrieval_service.retrieve(app.config, user, "quarterly numbers")
    assert result["items"], "expected a semantic hit"
    assert any(i["origin"] == "semantic" for i in result["items"])
    assert result["items"][0]["knowledge_item_id"] == str(item.id)


def test_structured_retrieval_finds_person_items(app, make_user):
    user = make_user()
    _seed_email(user, "m1", "sarah@x.com", "API docs", "please send the API documentation")
    result = knowledge_retrieval_service.retrieve(app.config, user, "what did Sarah ask me")
    assert result["items"], "expected a structured hit for Sarah"
    assert result["items"][0]["source"] == "outlook_mail"
    assert result["items"][0]["origin"] == "structured"


# ---------- prompt builder ----------

def test_prompt_builder_knowledge_block_and_priority():
    items = [{"source": "outlook_mail", "item_type": "email", "title": "API docs",
              "snippet": "send the docs by Friday", "importance_weight": 0.8}]
    bundle = {
        "current_user_message": "what did Sarah ask",
        "knowledge_items": items, "knowledge_priority": True,
    }
    body = prompt_builder.build_final_prompt(bundle, token_budget=24_000)
    sys_text = body["systemInstruction"]["parts"][0]["text"]
    assert "Knowledge from your connected apps" in sys_text
    assert "[mail]" in sys_text and "API docs" in sys_text


def test_prompt_builder_unchanged_without_knowledge():
    # No knowledge_items key -> byte-for-byte the old behavior (no KB block).
    bundle = {"current_user_message": "hi", "user_memories": [], "retrieved_conversations": []}
    body = prompt_builder.build_final_prompt(bundle, token_budget=24_000)
    assert "Knowledge from your connected apps" not in body["systemInstruction"]["parts"][0]["text"]


def test_rank_importance_weight_is_backward_compatible():
    now = 1_000_000.0
    # No importance_weight -> defaults to 1.0 (unchanged conversation ranking).
    ranked = prompt_builder.rank([{"score": 0.5, "created_at": now}], now_epoch=now)
    assert abs(ranked[0]["combined_rank"] - 0.5) < 1e-9
    # importance_weight scales the combined rank.
    ranked2 = prompt_builder.rank([{"score": 0.5, "created_at": now, "importance_weight": 0.4}], now_epoch=now)
    assert abs(ranked2[0]["combined_rank"] - 0.2) < 1e-9


# ---------- freshness ----------

def test_freshness_wants_latest():
    assert freshness_service.wants_latest("show me the latest emails") is True
    assert freshness_service.wants_latest("what did Sarah ask") is False


def test_stale_sources_flags_unsynced(app, make_user):
    from app.integrations.sync import delta_driver
    user = make_user()
    # A SyncState that has never synced is stale.
    delta_driver.get_or_create_state(str(user.id), "outlook_mail", "messages")
    assert "outlook_mail" in freshness_service.stale_sources(app.config, user)


# ---------- orchestrator wiring ----------

def test_orchestrator_plans_knowledge_query_task(app, make_user, monkeypatch):
    monkeypatch.setitem(app.config, "KNOWLEDGE_SYNC_ENABLED", True)
    user = make_user()
    items = [{"summary": "what did Sarah ask me yesterday", "entities": {}}]
    tasks = task_planner.build_tasks(user, app.config, items)
    assert len(tasks) == 1
    # It's a real knowledge task, NOT a "couldn't match that" failure.
    assert tasks[0]["tool"] == "knowledge_query"
    assert tasks[0]["status"] == "pending"
