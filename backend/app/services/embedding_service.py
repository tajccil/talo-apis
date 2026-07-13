"""Text embeddings via Gemini's embedding API, reusing the same
``GEMINI_API_KEY`` already configured for chat/vision rather than adding a
second LLM provider. Same never-raise contract as
:mod:`app.automation.vision`/``llm_extractor``: any failure (no key, network,
bad response) returns ``None``/an all-``None`` list, never an exception —
retrieval degrading to "skipped" must never break a chat turn.
"""
from __future__ import annotations

import logging

import requests

log = logging.getLogger(__name__)

_EMBED_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:embedContent"
_BATCH_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents"

# Gemini's embedding model is trained asymmetrically for these two roles —
# using the wrong one measurably hurts retrieval quality. Use DOCUMENT when
# embedding something for storage (a conversation summary) and QUERY when
# embedding the user's live question at retrieval time.
TASK_RETRIEVAL_DOCUMENT = "RETRIEVAL_DOCUMENT"
TASK_RETRIEVAL_QUERY = "RETRIEVAL_QUERY"


def is_enabled(config) -> bool:
    return bool(config.get("MEMORY_RETRIEVAL_ENABLED") and config.get("GEMINI_API_KEY"))


def embed_text(config, text: str, task_type: str = TASK_RETRIEVAL_DOCUMENT) -> list[float] | None:
    """Single text -> vector. ``None`` on any failure."""
    text = (text or "").strip()
    if not text:
        return None
    api_key = config.get("GEMINI_API_KEY")
    model = config.get("EMBEDDING_MODEL") or "gemini-embedding-001"
    dimension = config.get("EMBEDDING_DIMENSION") or 768
    timeout = config.get("QDRANT_TIMEOUT_SECONDS") or 10
    body = {
        "model": f"models/{model}", "content": {"parts": [{"text": text}]}, "taskType": task_type,
        "outputDimensionality": dimension,
    }
    try:
        resp = requests.post(
            _EMBED_ENDPOINT.format(model=model), params={"key": api_key}, json=body, timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001 — best-effort; never break the caller
        log.warning("embedding request failed: %s", exc)
        return None
    if resp.status_code != 200:
        log.warning("embedding Gemini HTTP %s: %s", resp.status_code, resp.text[:400])
        return None
    try:
        return resp.json()["embedding"]["values"]
    except Exception as exc:  # noqa: BLE001
        log.warning("embedding returned unparseable output: %s", exc)
        return None


def embed_texts(config, texts: list[str], task_type: str = TASK_RETRIEVAL_DOCUMENT) -> list[list[float] | None]:
    """Batch variant. Same-length output as ``texts``; per-item ``None`` on
    a per-item failure, and an all-``None`` list if the whole call fails."""
    texts = list(texts or [])
    if not texts:
        return []
    api_key = config.get("GEMINI_API_KEY")
    model = config.get("EMBEDDING_MODEL") or "gemini-embedding-001"
    dimension = config.get("EMBEDDING_DIMENSION") or 768
    timeout = config.get("QDRANT_TIMEOUT_SECONDS") or 10
    body = {
        "requests": [
            {"model": f"models/{model}", "content": {"parts": [{"text": t}]}, "taskType": task_type,
             "outputDimensionality": dimension}
            for t in texts
        ],
    }
    try:
        resp = requests.post(
            _BATCH_ENDPOINT.format(model=model), params={"key": api_key}, json=body, timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("batch embedding request failed: %s", exc)
        return [None] * len(texts)
    if resp.status_code != 200:
        log.warning("batch embedding Gemini HTTP %s: %s", resp.status_code, resp.text[:400])
        return [None] * len(texts)
    try:
        embeddings = resp.json()["embeddings"]
        return [e.get("values") for e in embeddings]
    except Exception as exc:  # noqa: BLE001
        log.warning("batch embedding returned unparseable output: %s", exc)
        return [None] * len(texts)
