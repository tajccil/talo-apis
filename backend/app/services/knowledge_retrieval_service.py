"""Unified retrieval across the whole knowledge base for a recall/aggregate
question. Combines two complementary signals and merges them:

- **Structured** (high precision): resolve the people/projects named in the
  query via the entity graph and pull their linked
  :class:`KnowledgeItem`s. This is what answers "everything about John" exactly.
- **Semantic** (recall): embed the query and search the shared Qdrant collection
  across ALL sources. Source words ("emails from Sarah") become a hard filter;
  people/projects are NOT filtered (that would re-introduce one-app-at-a-time
  answers) — they're surfaced by ranking.

Results are deduped by knowledge-item id, ranked by recency-decayed score ×
importance (reusing :func:`prompt_builder.rank`), with structured hits placed
before purely-semantic ones. Never raises — degrades to whatever signal is
available (structured-only when embeddings are off).
"""
from __future__ import annotations

import logging
import re
import time

from app.models.person import STATUS_ACTIVE, Person
from app.services import embedding_service, entity_query_service, prompt_builder
from app.services.vector_search_service import vector_search_service

log = logging.getLogger(__name__)

# Words in the query that scope retrieval to one (or more) sources (hard
# filter). Mail-word cues map to a LIST of both mail sources -- Gmail and
# Outlook Mail -- so "what emails do I have" doesn't silently exclude every
# Gmail-sourced item the way a single "outlook_mail" value used to.
# vector_search_service._match() already turns a list value into a MatchAny
# (OR) filter, so no other signature changes are needed for this.
_SOURCE_CUES = {
    "email": ["outlook_mail", "gmail"], "emails": ["outlook_mail", "gmail"],
    "mail": ["outlook_mail", "gmail"], "inbox": ["outlook_mail", "gmail"],
    "meeting": "outlook_calendar", "meetings": "outlook_calendar", "calendar": "outlook_calendar",
    "event": "outlook_calendar", "events": "outlook_calendar",
    "note": "onenote", "notes": "onenote", "onenote": "onenote",
    "task": "microsoft_todo", "tasks": "microsoft_todo", "todo": "microsoft_todo",
    "contact": "outlook_contacts", "contacts": "outlook_contacts",
}


def _source_filter(query: str) -> str | list[str] | None:
    lowered = query.lower()
    for cue, source in _SOURCE_CUES.items():
        if re.search(rf"\b{re.escape(cue)}\b", lowered):
            return source
    return None


def _persons_mentioned(user, query: str, limit: int = 5) -> list[Person]:
    """Active persons whose display name (or first name) appears in the query."""
    lowered = f" {query.lower()} "
    out = []
    for p in Person.objects(user_id=str(user.id), status=STATUS_ACTIVE):
        names = [p.display_name] + list(p.names or [])
        tokens = set()
        for n in names:
            for tok in (n or "").lower().split():
                if len(tok) >= 3:
                    tokens.add(tok)
        if any(f" {tok} " in lowered for tok in tokens):
            out.append(p)
            if len(out) >= limit:
                break
    return out


def _item_to_dict(item, *, score: float, origin: str) -> dict:
    ts = item.item_timestamp or item.created_at
    return {
        "knowledge_item_id": str(item.id),
        "source": item.source,
        "item_type": item.item_type,
        "title": item.title or "(untitled)",
        "snippet": (item.summary or item.title or "")[:400],
        "score": score,
        "importance_weight": max(0.1, item.importance or 0.5),
        "created_at": ts.timestamp() if ts else time.time(),
        "origin": origin,
    }


def retrieve(config, user, query: str, *, top_k: int | None = None) -> dict:
    """Return ``{"items": [...ranked...], "debug": [...]}``. Never raises."""
    top_k = top_k or config.get("KNOWLEDGE_RETRIEVAL_TOP_K", 20)
    by_id: dict[str, dict] = {}

    # --- structured (entity graph) ---
    try:
        for person in _persons_mentioned(user, query):
            for item in entity_query_service.person_knowledge(user, str(person.id), limit=top_k):
                by_id.setdefault(str(item.id), _item_to_dict(item, score=1.0, origin="structured"))
    except Exception as exc:  # noqa: BLE001
        log.warning("knowledge_retrieval: structured stage failed (%s)", exc)

    # --- semantic (shared Qdrant) ---
    try:
        if embedding_service.is_enabled(config):
            qv = embedding_service.embed_text(config, query, task_type=embedding_service.TASK_RETRIEVAL_QUERY)
            if qv is not None:
                must = {}
                source = _source_filter(query)
                if source:
                    must["source"] = source
                for hit in vector_search_service.search_knowledge(str(user.id), qv, must_payload=must, top_k=top_k):
                    payload = hit.get("payload") or {}
                    kid = payload.get("knowledge_item_id")
                    if not kid or kid in by_id:
                        continue  # structured hit for the same item wins (higher precision)
                    by_id[kid] = {
                        "knowledge_item_id": kid,
                        "source": payload.get("source"),
                        "item_type": payload.get("item_type"),
                        "title": payload.get("title") or "(untitled)",
                        "snippet": (payload.get("summary_text") or "")[:400],
                        "score": hit.get("score", 0.0),
                        "importance_weight": max(0.1, payload.get("importance") or 0.5),
                        "created_at": payload.get("created_at") or time.time(),
                        "origin": "semantic",
                    }
    except Exception as exc:  # noqa: BLE001
        log.warning("knowledge_retrieval: semantic stage failed (%s)", exc)

    ranked = prompt_builder.rank(list(by_id.values()), now_epoch=time.time())
    # Two-tier: structured (entity-exact) before purely-semantic, each by rank.
    ranked.sort(key=lambda r: (0 if r.get("origin") == "structured" else 1, -r.get("combined_rank", 0.0)))
    items = ranked[:top_k]
    debug = [{"knowledge_item_id": i["knowledge_item_id"], "source": i["source"],
              "score": round(i.get("combined_rank", 0.0), 4), "origin": i["origin"]} for i in items]
    return {"items": items, "debug": debug}
