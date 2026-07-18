"""Pure prompt-assembly logic: ranking retrieved conversations, estimating
token cost, and building the final Gemini request body under a token budget.
Deliberately has NO I/O (no Mongo, no Gemini, no Qdrant) so it's testable with
plain fixture strings — :mod:`app.services.context_manager` is what actually
sources the four context blocks this module formats and trims.
"""
from __future__ import annotations

from app.services.orchestrator_prompt import SYSTEM_PROMPT as _SYSTEM_PROMPT_TEMPLATE

_CHARS_PER_TOKEN = 4
_TOKEN_ESTIMATE_SAFETY_MARGIN = 1.15
_RECENCY_HALF_LIFE_DAYS = 30
# Per-source token caps for the knowledge block, so it can't starve the other
# context tiers within the shared budget (KB dominates on a recall turn).
_KB_CAP_PRIORITY = 8_000
_KB_CAP_CHAT = 3_000


def estimate_tokens(text: str) -> int:
    """A conservative chars/4 heuristic. Gemini's public API doesn't expose an
    offline tokenizer, and a real one (e.g. sentencepiece) would be a heavy
    dependency for something that only needs to be conservative and correctly
    *ordered*, not exact — the real hard limit is enforced server-side by
    Gemini itself."""
    if not text:
        return 0
    return int((len(text) / _CHARS_PER_TOKEN) * _TOKEN_ESTIMATE_SAFETY_MARGIN)


def rank(retrieved: list[dict], now_epoch: float) -> list[dict]:
    """Sort retrieved conversations by cosine score decayed by recency, so a
    similar-scoring but much older conversation never outranks yesterday's —
    directly the "yesterday's Outlook conversation should outrank a 6-month-old
    one with a similar score" requirement. Each item needs ``score`` and
    ``created_at`` (unix epoch seconds); adds ``combined_rank``."""
    ranked = []
    for item in retrieved:
        age_days = max(0.0, (now_epoch - (item.get("created_at") or now_epoch)) / 86400)
        decay = 0.5 ** (age_days / _RECENCY_HALF_LIFE_DAYS)
        # `importance_weight` defaults to 1.0, so conversation retrieval (which
        # doesn't set it) ranks exactly as before; knowledge items pass their
        # extracted importance to boost high-signal emails/events.
        combined = item.get("score", 0.0) * decay * item.get("importance_weight", 1.0)
        ranked.append({**item, "combined_rank": combined})
    ranked.sort(key=lambda x: x["combined_rank"], reverse=True)
    return ranked


def _memory_block(memories: list[dict]) -> str:
    if not memories:
        return ""
    lines = [f"- {m['category']}: {m['content']}" for m in memories]
    return "## What you know about this user (long-term memory)\n" + "\n".join(lines)


def _retrieved_block(retrieved: list[dict]) -> str:
    if not retrieved:
        return ""
    lines = []
    for item in retrieved:
        title = item.get("title") or "Untitled conversation"
        snippet = item.get("summary_text") or ""
        lines.append(f"- \"{title}\": {snippet}")
    return (
        "## Potentially relevant past conversations (semantic match, may not be exact)\n"
        + "\n".join(lines)
    )


def _knowledge_block(items: list[dict]) -> str:
    """Knowledge retrieved from the user's connected apps, grouped by source so
    cross-app answers read coherently (``[mail] "subject": summary``)."""
    if not items:
        return ""
    _labels = {
        "outlook_mail": "mail", "outlook_calendar": "calendar", "outlook_contacts": "contact",
        "microsoft_todo": "task", "onenote": "note",
    }
    lines = []
    for item in items:
        label = _labels.get(item.get("source"), item.get("item_type") or "item")
        title = item.get("title") or "(untitled)"
        snippet = item.get("snippet") or ""
        lines.append(f"- [{label}] \"{title}\": {snippet}")
    return (
        "## Knowledge from your connected apps (answer from these; cite the app; "
        "say you don't have it rather than inventing)\n" + "\n".join(lines)
    )


def _summary_block(summary: dict | None) -> str:
    if not summary:
        return ""
    return f"## Summary of this conversation so far\n{summary.get('summary', '')}"


def build_final_prompt(bundle: dict, token_budget: int) -> dict:
    """Assembles the literal Gemini REST body, applying the priority-drop
    order the user specified when the assembled context would exceed
    ``token_budget``: System Prompt > Current User Message > Recent Messages >
    User Memory > Retrieved Chats > Conversation Summary > Older Messages.
    System Prompt and the current message are never dropped; everything else
    is greedily kept (best-first within its own tier) while it still fits.
    """
    system_prompt = bundle.get("system_prompt") or _SYSTEM_PROMPT_TEMPLATE
    current_message = bundle.get("current_user_message") or ""
    recent_messages = bundle.get("recent_messages") or []  # [{role, text}], oldest-first
    memories = bundle.get("user_memories") or []
    retrieved = bundle.get("retrieved_conversations") or []
    summary = bundle.get("conversation_summary")
    knowledge = bundle.get("knowledge_items") or []
    knowledge_priority = bool(bundle.get("knowledge_priority"))

    used = estimate_tokens(system_prompt) + estimate_tokens(current_message)
    remaining = max(0, token_budget - used)

    # Recent messages: keep newest-first while they fit, then restore
    # chronological order for the final transcript.
    kept_recent = []
    for msg in reversed(recent_messages):
        cost = estimate_tokens(msg.get("text", ""))
        if cost > remaining:
            break
        kept_recent.append(msg)
        remaining -= cost
    kept_recent.reverse()

    def _fit_knowledge(cap):
        # Per-source cap so the knowledge block can't starve the other tiers.
        nonlocal remaining
        budget = min(remaining, cap)
        kept = []
        for it in knowledge:
            cost = estimate_tokens(f"{it.get('title', '')}: {it.get('snippet', '')}")
            if cost > budget:
                break
            kept.append(it)
            budget -= cost
            remaining -= cost
        return kept

    # Knowledge path: KB is primary evidence, kept right after recent messages.
    kept_knowledge = _fit_knowledge(_KB_CAP_PRIORITY) if knowledge_priority else []

    kept_memories = []
    for m in memories:
        cost = estimate_tokens(m.get("content", ""))
        if cost > remaining:
            break
        kept_memories.append(m)
        remaining -= cost

    kept_retrieved = []
    for item in retrieved:
        cost = estimate_tokens(item.get("summary_text", ""))
        if cost > remaining:
            break
        kept_retrieved.append(item)
        remaining -= cost

    # Chat path: KB is supplementary, kept after conversation retrieval.
    if not knowledge_priority:
        kept_knowledge = _fit_knowledge(_KB_CAP_CHAT)

    kept_summary = None
    if summary:
        cost = estimate_tokens(summary.get("summary", ""))
        if cost <= remaining:
            kept_summary = summary
            remaining -= cost

    system_parts = [system_prompt]
    if knowledge_priority:
        ordered_blocks = (
            _knowledge_block(kept_knowledge), _memory_block(kept_memories),
            _retrieved_block(kept_retrieved), _summary_block(kept_summary),
        )
    else:
        ordered_blocks = (
            _memory_block(kept_memories), _retrieved_block(kept_retrieved),
            _knowledge_block(kept_knowledge), _summary_block(kept_summary),
        )
    for block in ordered_blocks:
        if block:
            system_parts.append(block)

    contents = [
        {"role": "user" if m.get("role") == "user" else "model", "parts": [{"text": m.get("text", "")}]}
        for m in kept_recent
    ]
    contents.append({"role": "user", "parts": [{"text": current_message}]})

    return {
        "systemInstruction": {"parts": [{"text": "\n\n".join(system_parts)}]},
        "contents": contents,
        "generationConfig": {"temperature": 0.4},
    }
