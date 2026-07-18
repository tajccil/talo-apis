"""Regression guard for co-tenanting knowledge points and conversation points
in the same Qdrant collection.

Knowledge items (emails/events/...) and past-conversation summaries now share
one collection, distinguished by the ``kind`` payload field. ``search`` must
return ONLY conversations and ``search_knowledge`` ONLY knowledge, or the
original conversation-similarity memory feature silently starts surfacing
emails. This test wires a real in-memory Qdrant and asserts the isolation.
"""
from __future__ import annotations

from qdrant_client import QdrantClient
from qdrant_client.models import Distance, VectorParams

from app.integrations.vector.qdrant_client import _VectorStore
from app.services.vector_search_service import VectorSearchService, knowledge_point_id

_DIM = 4


def _service() -> VectorSearchService:
    client = QdrantClient(location=":memory:")
    client.create_collection(
        "kb_test", vectors_config=VectorParams(size=_DIM, distance=Distance.COSINE)
    )
    store = _VectorStore()
    store._client = client
    store._collection = "kb_test"
    store._dimension = _DIM
    return VectorSearchService(store=store)


def test_conversation_search_excludes_knowledge_points():
    svc = _service()
    vec = [1.0, 0.0, 0.0, 0.0]
    svc.upsert("u1", "conv-1", vec, {"title": "a chat"})
    svc.upsert_knowledge(
        "u1", knowledge_point_id("u1", "outlook_mail", "m1"), vec,
        {"source": "outlook_mail", "item_type": "email", "title": "an email"},
    )

    conv_hits = svc.search("u1", vec, top_k=10)
    assert [h["conversation_id"] for h in conv_hits] == ["conv-1"]
    assert all(h["payload"]["kind"] == "conversation" for h in conv_hits)


def test_knowledge_search_excludes_conversation_points():
    svc = _service()
    vec = [1.0, 0.0, 0.0, 0.0]
    svc.upsert("u1", "conv-1", vec, {"title": "a chat"})
    kp = knowledge_point_id("u1", "outlook_mail", "m1")
    svc.upsert_knowledge("u1", kp, vec, {"source": "outlook_mail", "item_type": "email"})

    kb_hits = svc.search_knowledge("u1", vec, top_k=10)
    assert [h["point_id"] for h in kb_hits] == [kp]
    assert all(h["payload"]["kind"] == "knowledge" for h in kb_hits)


def test_knowledge_search_source_filter():
    svc = _service()
    vec = [1.0, 0.0, 0.0, 0.0]
    svc.upsert_knowledge("u1", knowledge_point_id("u1", "outlook_mail", "m1"), vec,
                         {"source": "outlook_mail", "item_type": "email"})
    svc.upsert_knowledge("u1", knowledge_point_id("u1", "outlook_calendar", "e1"), vec,
                         {"source": "outlook_calendar", "item_type": "event"})

    mail_only = svc.search_knowledge("u1", vec, must_payload={"source": "outlook_mail"}, top_k=10)
    assert [h["payload"]["source"] for h in mail_only] == ["outlook_mail"]


def test_search_is_user_scoped():
    svc = _service()
    vec = [1.0, 0.0, 0.0, 0.0]
    svc.upsert_knowledge("u1", knowledge_point_id("u1", "outlook_mail", "m1"), vec,
                         {"source": "outlook_mail"})
    svc.upsert_knowledge("u2", knowledge_point_id("u2", "outlook_mail", "m2"), vec,
                         {"source": "outlook_mail"})

    assert len(svc.search_knowledge("u1", vec, top_k=10)) == 1


def test_delete_user_purges_both_kinds():
    svc = _service()
    vec = [1.0, 0.0, 0.0, 0.0]
    svc.upsert("u1", "conv-1", vec, {"title": "a chat"})
    svc.upsert_knowledge("u1", knowledge_point_id("u1", "outlook_mail", "m1"), vec,
                         {"source": "outlook_mail"})
    svc.upsert("u2", "conv-2", vec, {"title": "other user"})

    svc.delete_user("u1")

    assert svc.search("u1", vec, top_k=10) == []
    assert svc.search_knowledge("u1", vec, top_k=10) == []
    # Other users are untouched.
    assert [h["conversation_id"] for h in svc.search("u2", vec, top_k=10)] == ["conv-2"]
