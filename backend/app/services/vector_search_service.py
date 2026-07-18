"""Repository-style wrapper around Qdrant — the ONLY module that imports the
Qdrant query API directly. Every method wraps its call in a broad
``except Exception`` and returns an empty/false result on any failure: Qdrant
being unreachable degrades this to "no retrieval available," never a 500 for
the chat turn that happens to ask for it. Every query is scoped by
``user_id`` server-side (a Qdrant ``Filter``, never client-side
post-filtering), so a large/slow collection never risks leaking another
user's points even transiently.

Two kinds of point co-tenant the single collection, distinguished by the
``kind`` payload field:

- ``kind="conversation"`` — a past chat conversation's summary embedding
  (upsert/``search``/``delete_conversation``). This is the original memory
  feature.
- ``kind="knowledge"`` — a synced connected-app item (email/event/contact/
  task/note) embedding (``upsert_knowledge``/``search_knowledge``/
  ``delete_point``). Added for the executive-assistant knowledge base.

``search`` filters ``kind="conversation"`` and ``search_knowledge`` filters
``kind="knowledge"`` so the two never bleed into each other's results — the
conversation-similarity feature keeps returning ONLY conversations even though
knowledge points now share the collection.
"""
from __future__ import annotations

import logging
import uuid

from qdrant_client.models import (
    FieldCondition,
    Filter,
    FilterSelector,
    MatchAny,
    MatchValue,
    PointStruct,
)

from app.extensions import vector_store

log = logging.getLogger(__name__)

_POINT_NAMESPACE = uuid.UUID("6f6a1f0a-6e6e-4c7a-9c1e-8e6f6a1f0a01")
# Separate namespace so a knowledge point id can never collide with a
# conversation point id (which is uuid5 of the conversation id alone).
_KNOWLEDGE_NAMESPACE = uuid.UUID("9d2b7c33-1a4e-4f88-b0c2-2f9a7c331a4e")

KIND_CONVERSATION = "conversation"
KIND_KNOWLEDGE = "knowledge"


def point_id_for(conversation_id: str) -> str:
    """Deterministic point id for a conversation — re-embedding the SAME
    conversation overwrites its own point (idempotent upsert) instead of
    accumulating duplicates as its summary is regenerated over time."""
    return str(uuid.uuid5(_POINT_NAMESPACE, conversation_id))


def knowledge_point_id(user_id: str, source: str, source_id: str) -> str:
    """Deterministic point id for a synced knowledge item — re-embedding the
    same source item overwrites its own point (idempotent upsert)."""
    return str(uuid.uuid5(_KNOWLEDGE_NAMESPACE, f"{user_id}:{source}:{source_id}"))


def _match(value):
    """A ``MatchAny`` for a list value, else a plain ``MatchValue``."""
    if isinstance(value, (list, tuple, set)):
        return MatchAny(any=list(value))
    return MatchValue(value=value)


class VectorSearchService:
    def __init__(self, store=vector_store) -> None:
        self._store = store

    # --- conversation memory (original feature) ---
    def upsert(self, user_id: str, conversation_id: str, vector: list[float], payload: dict) -> bool:
        client = self._store.client()
        if client is None:
            return False
        try:
            point = PointStruct(
                id=point_id_for(conversation_id),
                vector=vector,
                payload={
                    "user_id": user_id,
                    "conversation_id": conversation_id,
                    "kind": KIND_CONVERSATION,
                    **payload,
                },
            )
            client.upsert(self._store.collection(), points=[point])
            return True
        except Exception as exc:  # noqa: BLE001 — Qdrant being down must never break a chat turn
            log.warning("vector_search: upsert failed for conversation %s (%s)", conversation_id, exc)
            return False

    def search(self, user_id: str, query_vector: list[float], top_k: int = 5,
               exclude_conversation_id: str | None = None) -> list[dict]:
        """Returns ``[{conversation_id, score, payload}]``, best matches first.
        Scoped to ``kind="conversation"`` so knowledge points (which now share
        the collection) never leak into conversation-similarity results.
        Always ``[]`` on any failure — never raises."""
        client = self._store.client()
        if client is None:
            return []
        must = [
            FieldCondition(key="user_id", match=MatchValue(value=user_id)),
            FieldCondition(key="kind", match=MatchValue(value=KIND_CONVERSATION)),
        ]
        must_not = []
        if exclude_conversation_id:
            must_not.append(FieldCondition(key="conversation_id", match=MatchValue(value=exclude_conversation_id)))
        try:
            result = client.query_points(
                self._store.collection(),
                query=query_vector,
                query_filter=Filter(must=must, must_not=must_not or None),
                limit=top_k,
            )
            return [
                {"conversation_id": p.payload.get("conversation_id"), "score": p.score, "payload": p.payload}
                for p in result.points
            ]
        except Exception as exc:  # noqa: BLE001
            log.warning("vector_search: search failed for user %s (%s)", user_id, exc)
            return []

    def delete_conversation(self, conversation_id: str) -> None:
        client = self._store.client()
        if client is None:
            return
        try:
            client.delete(self._store.collection(), points_selector=[point_id_for(conversation_id)])
        except Exception as exc:  # noqa: BLE001
            log.warning("vector_search: delete failed for conversation %s (%s)", conversation_id, exc)

    # --- knowledge base (synced connected-app items) ---
    def upsert_knowledge(self, user_id: str, point_id: str, vector: list[float], payload: dict) -> bool:
        """Upsert one knowledge point. ``payload`` should carry the retrieval
        metadata (source, item_type, source_id, people, projects, orgs,
        item_timestamp, priority, importance, title, summary_text, created_at)."""
        client = self._store.client()
        if client is None:
            return False
        try:
            point = PointStruct(
                id=point_id,
                vector=vector,
                payload={"user_id": user_id, "kind": KIND_KNOWLEDGE, **payload},
            )
            client.upsert(self._store.collection(), points=[point])
            return True
        except Exception as exc:  # noqa: BLE001
            log.warning("vector_search: knowledge upsert failed for point %s (%s)", point_id, exc)
            return False

    def search_knowledge(self, user_id: str, query_vector: list[float], *,
                         must_payload: dict | None = None, top_k: int = 20) -> list[dict]:
        """Semantic search over ``kind="knowledge"`` points for a user.

        ``must_payload`` adds hard filters (e.g. ``{"source": "outlook_mail"}``
        for "emails from Sarah", or ``{"item_type": ["email", "event"]}``) — use
        it ONLY for explicit source/type scoping. People/projects/date boosting
        is done by the ranking layer, not by filtering, so a query about a person
        still surfaces every source. Returns ``[{point_id, score, payload}]``;
        always ``[]`` on failure."""
        client = self._store.client()
        if client is None:
            return []
        must = [
            FieldCondition(key="user_id", match=MatchValue(value=user_id)),
            FieldCondition(key="kind", match=MatchValue(value=KIND_KNOWLEDGE)),
        ]
        for key, value in (must_payload or {}).items():
            must.append(FieldCondition(key=key, match=_match(value)))
        try:
            result = client.query_points(
                self._store.collection(),
                query=query_vector,
                query_filter=Filter(must=must),
                limit=top_k,
            )
            return [
                {"point_id": str(p.id), "score": p.score, "payload": p.payload}
                for p in result.points
            ]
        except Exception as exc:  # noqa: BLE001
            log.warning("vector_search: knowledge search failed for user %s (%s)", user_id, exc)
            return []

    def delete_point(self, point_id: str) -> None:
        """Delete a single point by id (used when a synced item is @removed)."""
        client = self._store.client()
        if client is None:
            return
        try:
            client.delete(self._store.collection(), points_selector=[point_id])
        except Exception as exc:  # noqa: BLE001
            log.warning("vector_search: delete_point failed for %s (%s)", point_id, exc)

    def delete_user(self, user_id: str) -> None:
        """Delete ALL of a user's points (both kinds) — used by GDPR erasure so
        embeddings are purged alongside the Mongo rows."""
        client = self._store.client()
        if client is None:
            return
        try:
            client.delete(
                self._store.collection(),
                points_selector=FilterSelector(
                    filter=Filter(must=[FieldCondition(key="user_id", match=MatchValue(value=user_id))])
                ),
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("vector_search: delete_user failed for %s (%s)", user_id, exc)


vector_search_service = VectorSearchService()
