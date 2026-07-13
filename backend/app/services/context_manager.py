"""Builds the four-source context bundle (system prompt, current
conversation, user memory, retrieved past conversations) that
:mod:`app.services.prompt_builder` formats into the final Gemini request.

This is deliberately the ONLY integration point where long-term
memory/retrieval touches the chat flow — see the single call site in
``app.automation.collect_service``, which plugs it in ONLY at the free-form
conversational fallback (vision/smalltalk), never at deterministic
tool-routing. Injecting retrieved-conversation context into the calendar/email
slot-filling prompt would risk the model inferring bogus field values from
unrelated past chats, for no stated benefit.
"""
from __future__ import annotations

import logging
import time

from app.automation import conversation_context
from app.models.chat_message import ROLE_USER
from app.models.conversation_summary import ConversationSummary
from app.services import embedding_service, memory_service, prompt_builder
from app.services.vector_search_service import vector_search_service

log = logging.getLogger(__name__)

_DEFAULT_TOKEN_BUDGET = 24_000


def build_context(config, user, conversation_id: str | None, message: str, top_k: int = 5) -> dict:
    """Loads all four sources and returns the un-trimmed bundle; trimming to
    a token budget happens in :func:`prompt_builder.build_final_prompt`.
    Every source degrades gracefully to empty on failure — this function
    itself never raises, so a broken Qdrant/Gemini call never blocks a reply.
    """
    system_prompt = None  # prompt_builder supplies its own default

    recent = conversation_context.load_recent_messages(user, conversation_id)
    recent_messages = [
        {"role": "user" if m.role == ROLE_USER else "assistant", "text": (m.text or "")}
        for m in recent
        if (m.text or "").strip()
    ]

    memories = [m.to_public_dict() for m in memory_service.memories_for_prompt(user)]

    summary_obj = None
    if conversation_id:
        summary_doc = ConversationSummary.objects(conversation_id=conversation_id).first()
        if summary_doc:
            summary_obj = {"summary": summary_doc.summary}

    retrieved = _retrieve_relevant_conversations(config, user, conversation_id, message, top_k)

    return {
        "system_prompt": system_prompt,
        "current_user_message": message,
        "recent_messages": recent_messages,
        "user_memories": memories,
        "retrieved_conversations": retrieved,
        "conversation_summary": summary_obj,
    }


def _retrieve_relevant_conversations(config, user, conversation_id, message, top_k) -> list[dict]:
    if not embedding_service.is_enabled(config):
        return []
    query_vector = embedding_service.embed_text(config, message, task_type=embedding_service.TASK_RETRIEVAL_QUERY)
    if query_vector is None:
        return []
    hits = vector_search_service.search(
        str(user.id), query_vector, top_k=top_k, exclude_conversation_id=conversation_id,
    )
    if not hits:
        return []
    ranked = prompt_builder.rank(
        [{"conversation_id": h["conversation_id"], "score": h["score"],
          "title": h["payload"].get("title"), "created_at": h["payload"].get("created_at", 0),
          "summary_text": h["payload"].get("summary_text", "")} for h in hits],
        now_epoch=time.time(),
    )
    # Hydrate summary text for display/injection in one query, not N.
    conv_ids = [r["conversation_id"] for r in ranked]
    summaries = {s.conversation_id: s for s in ConversationSummary.objects(conversation_id__in=conv_ids)}
    for item in ranked:
        summary = summaries.get(item["conversation_id"])
        if summary:
            item["summary_text"] = summary.summary
    return ranked


def build_prompt(config, user, conversation_id: str | None, message: str,
                  token_budget: int = _DEFAULT_TOKEN_BUDGET) -> tuple[dict, dict]:
    """Convenience wrapper: build the context bundle and format it in one
    call. Returns ``(gemini_body, retrieval_debug)`` — the debug dict is what
    gets stored on the assistant's persisted message for the transparency
    endpoint (which conversations were retrieved, at what score)."""
    bundle = build_context(config, user, conversation_id, message, top_k=config.get("MEMORY_RETRIEVAL_TOP_K", 5))
    body = prompt_builder.build_final_prompt(bundle, token_budget)
    retrieval_debug = {
        "retrieved_context": [
            {"conversation_id": r["conversation_id"], "title": r.get("title"), "score": r.get("score")}
            for r in bundle["retrieved_conversations"]
        ],
        "memory_used": [m["memory_id"] for m in bundle["user_memories"]],
    }
    return body, retrieval_debug
