"""Generates/regenerates a conversation's rolling summary and, on success,
immediately embeds + upserts it into Qdrant — summarization and embedding are
triggered together so they never drift out of sync (a summary is never left
un-embedded, and an embedding never grows stale relative to its summary).
"""
from __future__ import annotations

import json
import logging

import requests

from app.automation import conversation_context
from app.models.conversation_embedding import ConversationEmbedding
from app.models.conversation_summary import ConversationSummary
from app.models.types import utcnow
from app.services import embedding_service, vector_search_service

log = logging.getLogger(__name__)

_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

_SYSTEM = (
    "Summarize this conversation for long-term recall by an automation assistant. "
    "Extract: a short prose summary (2-4 sentences), key_decisions (list of short "
    "phrases), important_facts (list — durable facts stated, not chit-chat), topics "
    "(list of short tags), entities (list — people/services/products/accounts named). "
    'Respond with JSON only: {"summary": "...", "key_decisions": [...], '
    '"important_facts": [...], "topics": [...], "entities": [...]}.'
)


def needs_regeneration(conversation_id: str, every_n_messages: int = 8) -> bool:
    """True if no summary exists yet, or the conversation has grown by at
    least ``every_n_messages`` since the last one was generated."""
    from app.models.chat_message import ChatMessage

    current_count = ChatMessage.objects(conversation_id=conversation_id).count()
    if current_count == 0:
        return False
    existing = ConversationSummary.objects(conversation_id=conversation_id).first()
    if existing is None:
        return True
    return current_count - existing.message_count_at_summary >= every_n_messages


def _generate_summary_json(config, transcript_text: str) -> dict | None:
    api_key = config.get("GEMINI_API_KEY")
    model = config.get("GEMINI_MODEL") or "gemini-2.5-pro"
    timeout = config.get("LLM_TIMEOUT_SECONDS") or 20
    body = {
        "systemInstruction": {"parts": [{"text": _SYSTEM}]},
        "contents": [{"role": "user", "parts": [{"text": transcript_text}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
    }
    try:
        resp = requests.post(_ENDPOINT.format(model=model), params={"key": api_key}, json=body, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 — best-effort; never break the post-turn hook
        log.warning("conversation_summary request failed: %s", exc)
        return None
    if resp.status_code != 200:
        log.warning("conversation_summary Gemini HTTP %s: %s", resp.status_code, resp.text[:400])
        return None
    try:
        data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except Exception as exc:  # noqa: BLE001
        log.warning("conversation_summary returned unparseable output: %s", exc)
        return None


def generate_summary(config, user, conversation_id: str) -> ConversationSummary | None:
    """Generates (or regenerates in place) the conversation's summary, then
    embeds + upserts it into Qdrant. Returns ``None`` on any failure — the
    caller keeps whatever summary existed before; it's never blanked out."""
    messages = conversation_context.load_all_messages(user, conversation_id)
    if not messages:
        return None
    transcript = conversation_context.build_history_text(messages)
    if not transcript.strip():
        return None

    parsed = _generate_summary_json(config, transcript)
    if parsed is None:
        return None

    existing = ConversationSummary.objects(conversation_id=conversation_id).first()
    summary = existing or ConversationSummary(conversation_id=conversation_id, user_id=str(user.id))
    summary.summary = str(parsed.get("summary") or "").strip()
    summary.key_decisions = [str(x) for x in (parsed.get("key_decisions") or [])]
    summary.important_facts = [str(x) for x in (parsed.get("important_facts") or [])]
    summary.topics = [str(x) for x in (parsed.get("topics") or [])]
    summary.entities = [str(x) for x in (parsed.get("entities") or [])]
    summary.message_count_at_summary = len(messages)
    summary.updated_at = utcnow()
    if not summary.summary:
        return None
    summary.save()

    _embed_and_upsert(config, user, summary)
    return summary


def _embed_and_upsert(config, user, summary: ConversationSummary) -> None:
    if not embedding_service.is_enabled(config):
        return
    vector = embedding_service.embed_text(
        config, summary.embedding_text(), task_type=embedding_service.TASK_RETRIEVAL_DOCUMENT,
    )
    if vector is None:
        return

    from app.models.conversation import Conversation

    convo = Conversation.objects(id=summary.conversation_id).first()
    title = (convo.title if convo else None) or "Untitled conversation"
    created_at = int((convo.created_at or utcnow()).timestamp()) if convo else 0

    ok = vector_search_service.vector_search_service.upsert(
        str(user.id), summary.conversation_id, vector,
        {"title": title, "created_at": created_at, "summary_version": summary.message_count_at_summary},
    )
    if not ok:
        return

    embedding = ConversationEmbedding.objects(conversation_id=summary.conversation_id).first()
    embedding = embedding or ConversationEmbedding(
        conversation_id=summary.conversation_id, user_id=str(user.id),
        qdrant_point_id=vector_search_service.point_id_for(summary.conversation_id),
        dimension=len(vector),
    )
    embedding.embedding_model = config.get("EMBEDDING_MODEL") or "text-embedding-004"
    embedding.embedded_summary_version = summary.message_count_at_summary
    embedding.dimension = len(vector)
    embedding.updated_at = utcnow()
    embedding.save()
