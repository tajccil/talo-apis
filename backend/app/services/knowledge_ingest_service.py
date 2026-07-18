"""Two-phase ingestion of a normalized connected-app item into the knowledge
base. Mirrors :mod:`app.services.post_turn_service`: each side effect is wrapped
so a failure in enrichment/embedding never corrupts the durable record.

Phase 1 — :func:`persist_item`: ALWAYS runs, no LLM. Upserts a
:class:`KnowledgeItem` keyed on ``(user_id, source, source_id)``. An unchanged
``content_hash`` is a cheap no-op (so delta redelivery is free); a changed one
updates in place and resets ``enriched``/``embedded`` so Phase 2 re-runs.

Phase 2 — :func:`enrich_item`: LLM extraction + embedding + Qdrant upsert +
(when the entity graph exists) entity linking. Runs on the ``sync`` Celery
queue, never the interactive ``llm`` queue.

:func:`remove_item` handles provider ``@removed`` deletions: soft-delete the
row, drop the Qdrant point, and cascade-delete its entity links.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import logging
from datetime import datetime, timezone

from app.automation import knowledge_extractor
from app.models.knowledge_item import KnowledgeItem
from app.models.types import utcnow
from app.services import embedding_service
from app.services.vector_search_service import knowledge_point_id, vector_search_service

log = logging.getLogger(__name__)


def _content_hash(normalized: dict) -> str:
    """Stable hash over the parts that matter for re-extraction/re-embedding."""
    payload = {"title": normalized.get("title"), "text": normalized.get("text"), "raw": normalized.get("raw")}
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _parse_timestamp(value) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def persist_item(user_id: str, source: str, item_type: str, normalized: dict) -> tuple[KnowledgeItem | None, bool]:
    """Phase 1. Returns ``(item, changed)``. ``changed`` is True when the item is
    new or its content changed (i.e. Phase 2 enrichment should run). Never raises
    — a bad item is logged and skipped (returns ``(None, False)``)."""
    source_id = normalized.get("source_id")
    if not source_id:
        log.warning("knowledge_ingest: item from %s has no source_id, skipping", source)
        return None, False
    try:
        content_hash = _content_hash(normalized)
        item = KnowledgeItem.objects(user_id=user_id, source=source, source_id=source_id).first()
        if item is not None and item.content_hash == content_hash and not item.is_deleted:
            return item, False  # unchanged — cheap no-op (the delta-redelivery fast path)

        if item is None:
            item = KnowledgeItem(user_id=user_id, source=source, source_id=source_id, item_type=item_type)
        item.item_type = item_type
        item.etag = normalized.get("etag")
        item.content_hash = content_hash
        item.raw = normalized.get("raw") or {}
        item.title = normalized.get("title")
        item.item_timestamp = _parse_timestamp(normalized.get("item_timestamp"))
        item.is_deleted = False
        # Reset enrichment so Phase 2 re-runs against the new content.
        item.enriched = False
        item.embedded = False
        item.updated_at = utcnow()
        item.save()
        return item, True
    except Exception as exc:  # noqa: BLE001 — one bad item must not abort a sync batch
        log.warning("knowledge_ingest: persist failed for %s/%s (%s)", source, source_id, exc)
        return None, False


def _embedding_text(item: KnowledgeItem) -> str:
    parts = [item.title or "", item.summary or ""]
    raw = item.raw or {}
    for key in ("snippet", "body", "text", "preview"):
        if raw.get(key):
            parts.append(str(raw[key]))
            break
    return "\n".join(p for p in parts if p).strip()


def _qdrant_payload(item: KnowledgeItem) -> dict:
    ts = item.item_timestamp or item.created_at or utcnow()
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return {
        "source": item.source,
        "item_type": item.item_type,
        "source_id": item.source_id,
        "knowledge_item_id": str(item.id),
        "people": list(item.people or []),
        "projects": list(item.projects or []),
        "orgs": list(item.orgs or []),
        "priority": item.priority,
        "importance": item.importance or 0.0,
        "title": item.title,
        "summary_text": item.summary or "",
        "item_timestamp": ts.isoformat(),
        # Epoch seconds for the recency-decay ranker (prompt_builder.rank).
        "created_at": ts.timestamp(),
    }


def enrich_item(config, item: KnowledgeItem) -> KnowledgeItem:
    """Phase 2. Extract structured knowledge, embed, upsert to Qdrant, and link
    entities. Each step is independent and best-effort; a failure leaves the
    durable row intact and the relevant flag False so a later pass retries."""
    normalized = {"title": item.title, "text": _embedding_text(item) or item.title, "raw": item.raw or {}}
    # --- extraction ---
    try:
        fields = knowledge_extractor.extract_knowledge(config, item.item_type, normalized)
        for key, value in fields.items():
            setattr(item, key, value)
        item.extractor_version = knowledge_extractor.EXTRACTOR_VERSION
        item.enriched = True
        item.updated_at = utcnow()
        item.save()
    except Exception as exc:  # noqa: BLE001
        log.warning("knowledge_ingest: enrich(extract) failed for %s (%s)", item.id, exc)

    # --- embedding + Qdrant upsert ---
    try:
        if config.get("GEMINI_API_KEY"):
            text = _embedding_text(item)
            vector = embedding_service.embed_text(config, text, embedding_service.TASK_RETRIEVAL_DOCUMENT)
            if vector is not None:
                point_id = knowledge_point_id(item.user_id, item.source, item.source_id)
                if vector_search_service.upsert_knowledge(item.user_id, point_id, vector, _qdrant_payload(item)):
                    item.embedding_point_id = point_id
                    item.embedded = True
                    item.save()
    except Exception as exc:  # noqa: BLE001
        log.warning("knowledge_ingest: enrich(embed) failed for %s (%s)", item.id, exc)

    # --- entity linking (Phase 3; no-op until the graph service exists) ---
    _link_entities(item)
    return item


def _link_entities(item: KnowledgeItem) -> None:
    """Best-effort call into the entity-graph linker. Resolved lazily so the
    ingestion pipeline works before the graph subsystem lands (mirrors the
    optional-collection pattern in erasure_service)."""
    try:
        module = importlib.import_module("app.services.entity_linking_service")
    except ImportError:
        return
    try:
        module.link_knowledge_item(item)
    except Exception as exc:  # noqa: BLE001
        log.warning("knowledge_ingest: entity linking failed for %s (%s)", item.id, exc)


def remove_item(user_id: str, source: str, source_id: str) -> bool:
    """Handle a provider ``@removed`` marker: soft-delete the row, drop its
    Qdrant point, and cascade-delete its entity links. Returns True if a row was
    found. Idempotent."""
    try:
        item = KnowledgeItem.objects(user_id=user_id, source=source, source_id=source_id).first()
        if item is None:
            return False
        if item.embedding_point_id:
            vector_search_service.delete_point(item.embedding_point_id)
        _unlink_entities(user_id, str(item.id))
        item.is_deleted = True
        item.embedded = False
        item.updated_at = utcnow()
        item.save()
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("knowledge_ingest: remove failed for %s/%s (%s)", source, source_id, exc)
        return False


def _unlink_entities(user_id: str, knowledge_item_id: str) -> None:
    try:
        module = importlib.import_module("app.services.entity_linking_service")
    except ImportError:
        return
    try:
        module.unlink_knowledge_item(user_id, knowledge_item_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("knowledge_ingest: entity unlink failed for %s (%s)", knowledge_item_id, exc)
