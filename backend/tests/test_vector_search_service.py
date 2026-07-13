"""VectorSearchService: upsert/search round-trip against Qdrant's in-memory
client (``QDRANT_URL=":memory:"`` in TestConfig — no Docker/network needed),
user-isolation, and graceful degradation when Qdrant is unreachable.
"""
from __future__ import annotations

from app.services.vector_search_service import VectorSearchService, point_id_for


def _vec(seed: float) -> list[float]:
    return [seed] * 768


def test_upsert_and_search_round_trip(app):
    svc = VectorSearchService()
    assert svc.upsert("user-1", "convo-1", _vec(0.9), {"title": "Outlook integration"}) is True

    hits = svc.search("user-1", _vec(0.9), top_k=5)
    assert len(hits) == 1
    assert hits[0]["conversation_id"] == "convo-1"
    assert hits[0]["payload"]["title"] == "Outlook integration"


def test_search_scoped_to_user_never_leaks_another_users_points(app):
    svc = VectorSearchService()
    svc.upsert("user-a", "convo-a", _vec(0.9), {"title": "A's conversation"})
    svc.upsert("user-b", "convo-b", _vec(0.9), {"title": "B's conversation"})

    hits_a = svc.search("user-a", _vec(0.9), top_k=10)
    assert [h["conversation_id"] for h in hits_a] == ["convo-a"]

    hits_b = svc.search("user-b", _vec(0.9), top_k=10)
    assert [h["conversation_id"] for h in hits_b] == ["convo-b"]


def test_search_excludes_current_conversation(app):
    svc = VectorSearchService()
    svc.upsert("user-1", "convo-old", _vec(0.9), {"title": "old"})
    svc.upsert("user-1", "convo-current", _vec(0.9), {"title": "current"})

    hits = svc.search("user-1", _vec(0.9), top_k=10, exclude_conversation_id="convo-current")
    assert [h["conversation_id"] for h in hits] == ["convo-old"]


def test_reembedding_same_conversation_overwrites_not_duplicates(app):
    svc = VectorSearchService()
    svc.upsert("user-1", "convo-1", _vec(0.1), {"title": "v1"})
    svc.upsert("user-1", "convo-1", _vec(0.2), {"title": "v2"})

    hits = svc.search("user-1", _vec(0.2), top_k=10)
    assert len(hits) == 1
    assert hits[0]["payload"]["title"] == "v2"


def test_point_id_is_deterministic():
    assert point_id_for("convo-1") == point_id_for("convo-1")
    assert point_id_for("convo-1") != point_id_for("convo-2")


def test_graceful_degradation_when_qdrant_unreachable(app, monkeypatch):
    from app.extensions import vector_store

    monkeypatch.setattr(vector_store, "client", lambda: None)
    svc = VectorSearchService()
    assert svc.upsert("user-1", "convo-1", _vec(0.1), {}) is False
    assert svc.search("user-1", _vec(0.1)) == []
    svc.delete_conversation("convo-1")  # must not raise
