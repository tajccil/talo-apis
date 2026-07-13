"""Repository-style wrapper around Qdrant — the ONLY module that imports the
Qdrant query API directly. Every method wraps its call in a broad
``except Exception`` and returns an empty/false result on any failure: Qdrant
being unreachable degrades this to "no retrieval available," never a 500 for
the chat turn that happens to ask for it. Every query is scoped by
``user_id`` server-side (a Qdrant ``Filter``, never client-side
post-filtering), so a large/slow collection never risks leaking another
user's points even transiently.
"""
from __future__ import annotations

import logging
import uuid

from qdrant_client.models import FieldCondition, Filter, MatchValue, PointStruct

from app.extensions import vector_store

log = logging.getLogger(__name__)

_POINT_NAMESPACE = uuid.UUID("6f6a1f0a-6e6e-4c7a-9c1e-8e6f6a1f0a01")


def point_id_for(conversation_id: str) -> str:
    """Deterministic point id for a conversation — re-embedding the SAME
    conversation overwrites its own point (idempotent upsert) instead of
    accumulating duplicates as its summary is regenerated over time."""
    return str(uuid.uuid5(_POINT_NAMESPACE, conversation_id))


class VectorSearchService:
    def __init__(self, store=vector_store) -> None:
        self._store = store

    def upsert(self, user_id: str, conversation_id: str, vector: list[float], payload: dict) -> bool:
        client = self._store.client()
        if client is None:
            return False
        try:
            point = PointStruct(
                id=point_id_for(conversation_id),
                vector=vector,
                payload={"user_id": user_id, "conversation_id": conversation_id, **payload},
            )
            client.upsert(self._store.collection(), points=[point])
            return True
        except Exception as exc:  # noqa: BLE001 — Qdrant being down must never break a chat turn
            log.warning("vector_search: upsert failed for conversation %s (%s)", conversation_id, exc)
            return False

    def search(self, user_id: str, query_vector: list[float], top_k: int = 5,
               exclude_conversation_id: str | None = None) -> list[dict]:
        """Returns ``[{conversation_id, score, payload}]``, best matches first.
        Always ``[]`` on any failure — never raises."""
        client = self._store.client()
        if client is None:
            return []
        must = [FieldCondition(key="user_id", match=MatchValue(value=user_id))]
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


vector_search_service = VectorSearchService()
