"""Qdrant connection lifecycle: a Flask-extension-style singleton, mirroring
``app/extensions.py``'s ``_MongoEngine``.

This app's MongoDB is plain self-hosted (not Atlas), so there is no native
vector search to lean on — Qdrant is a new, optional service. Every caller of
:func:`client` must treat a ``None``/unreachable client as "no retrieval
available," never an error: memory/retrieval is a nice-to-have layered on top
of the deterministic automation flow, not something that may ever break a chat
turn just because the vector store is down or unconfigured.
"""
from __future__ import annotations

import logging
import time

from qdrant_client import QdrantClient
from qdrant_client.http.exceptions import UnexpectedResponse
from qdrant_client.models import Distance, VectorParams

log = logging.getLogger(__name__)

_HEALTH_CACHE_SECONDS = 30


class _VectorStore:
    def __init__(self) -> None:
        self._client: QdrantClient | None = None
        self._collection: str | None = None
        self._dimension: int | None = None
        self._last_health_check: float = 0.0
        self._last_health_result: bool = False

    def init_app(self, app) -> None:
        """Build the client lazily; never raise — a bad/missing config just
        means :func:`client` returns ``None`` and retrieval is skipped."""
        url = app.config.get("QDRANT_URL") or ""
        collection = app.config.get("QDRANT_COLLECTION") or "conversation_embeddings"
        dimension = int(app.config.get("EMBEDDING_DIMENSION") or 768)
        api_key = app.config.get("QDRANT_API_KEY") or None
        self._collection = collection
        self._dimension = dimension
        if not url:
            self._client = None
            return
        try:
            if url == ":memory:":
                self._client = QdrantClient(location=":memory:")
            else:
                self._client = QdrantClient(url=url, api_key=api_key, timeout=app.config.get("QDRANT_TIMEOUT_SECONDS", 5))
            self._ensure_collection()
        except Exception as exc:  # noqa: BLE001 — never crash app boot over an optional integration
            log.warning("qdrant: could not connect at init (%s) — retrieval will be skipped", exc)
            self._client = None

    def _ensure_collection(self) -> None:
        if self._client is None or self._collection is None:
            return
        try:
            existing = {c.name for c in self._client.get_collections().collections}
            if self._collection in existing:
                return
            self._client.create_collection(
                self._collection,
                vectors_config=VectorParams(size=self._dimension, distance=Distance.COSINE),
            )
        except UnexpectedResponse as exc:
            # Both gunicorn workers boot at once and race to create the collection
            # on a fresh Qdrant volume: they each see it missing, both POST, and
            # the loser gets a 409 "already exists". The collection is there, so
            # that is success — only warn on genuinely unexpected responses.
            if exc.status_code == 409:
                return
            log.warning("qdrant: could not ensure collection %s (%s)", self._collection, exc)
        except Exception as exc:  # noqa: BLE001
            log.warning("qdrant: could not ensure collection %s (%s)", self._collection, exc)

    def client(self) -> QdrantClient | None:
        return self._client

    def collection(self) -> str:
        return self._collection or "conversation_embeddings"

    def healthy(self) -> bool:
        """Cheap, cached health check (avoid pinging Qdrant on every request)."""
        now = time.monotonic()
        if now - self._last_health_check < _HEALTH_CACHE_SECONDS:
            return self._last_health_result
        self._last_health_check = now
        if self._client is None:
            self._last_health_result = False
            return False
        try:
            self._client.get_collections()
            self._last_health_result = True
        except Exception:  # noqa: BLE001
            self._last_health_result = False
        return self._last_health_result


vector_store = _VectorStore()
