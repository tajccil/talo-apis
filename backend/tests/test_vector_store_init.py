"""_VectorStore._ensure_collection: on a fresh Qdrant volume the two gunicorn
workers race to create the collection, so the loser gets a 409 "already
exists". That is success, not an error — it must be swallowed silently while
genuinely unexpected responses still surface as a warning.
"""
from __future__ import annotations

import logging
from unittest.mock import MagicMock

from qdrant_client.http.exceptions import UnexpectedResponse

from app.integrations.vector.qdrant_client import _VectorStore


def _store_with_client(client) -> _VectorStore:
    store = _VectorStore()
    store._client = client
    store._collection = "conversation_embeddings"
    store._dimension = 768
    return store


def _unexpected(status_code: int) -> UnexpectedResponse:
    return UnexpectedResponse(
        status_code,
        "Conflict",
        b'{"status":{"error":"Collection `conversation_embeddings` already exists!"}}',
        None,
    )


def test_ensure_collection_swallows_409_from_racing_worker(caplog):
    client = MagicMock()
    # Both workers saw an empty list, so this one still tries to create it.
    client.get_collections.return_value.collections = []
    client.create_collection.side_effect = _unexpected(409)

    with caplog.at_level(logging.WARNING):
        _store_with_client(client)._ensure_collection()  # must not raise

    assert not [r for r in caplog.records if "could not ensure collection" in r.message]


def test_ensure_collection_warns_on_unexpected_response(caplog):
    client = MagicMock()
    client.get_collections.return_value.collections = []
    client.create_collection.side_effect = _unexpected(500)

    with caplog.at_level(logging.WARNING):
        _store_with_client(client)._ensure_collection()  # still must not raise

    assert [r for r in caplog.records if "could not ensure collection" in r.message]


def test_ensure_collection_skips_create_when_already_present(caplog):
    client = MagicMock()
    existing = MagicMock()
    existing.name = "conversation_embeddings"
    client.get_collections.return_value.collections = [existing]

    with caplog.at_level(logging.WARNING):
        _store_with_client(client)._ensure_collection()

    client.create_collection.assert_not_called()
