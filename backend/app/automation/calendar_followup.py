"""Calendar list → analysis / selection follow-ups over active result set (PR4).

Orchestration only — no Calendar connector changes. Uses
``calendar_context.last_search_results`` / ``lastWindow``.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

_ANALYTICAL_CAL_RE = re.compile(
    r"\b(?:which|what)\b.{0,60}\b(?:important|skip|conflict|free\s+time|matter)\b"
    r"|\b(?:conflicts?|free\s+time|can\s+(?:i\s+)?skip)\b"
    r"|\bmost\s+important\s+(?:meeting|event)\b"
    r"|\bsummar(?:ize|ise)\s+(?:them|these|those|my\s+(?:meetings?|events?))\b",
    re.I,
)

_SHOW_MORE_CAL_RE = re.compile(
    r"\bshow\s+(?:me\s+)?more(?:\s+(?:events?|meetings?))?\b"
    r"|\b(?:next|more)\s+(?:page|batch)\b",
    re.I,
)


def is_analytical_calendar_followup(message: str) -> bool:
    text = (message or "").strip()
    if not text:
        return False
    # Explicit new window overrides cache.
    if re.search(r"\b(?:today|tomorrow|next\s+week|this\s+week)'?s?\s+(?:meetings?|events?|schedule)\b", text, re.I):
        return False
    if re.search(r"\b(?:list|show|find|search)\s+(?:my\s+)?(?:meetings?|events?)\b", text, re.I):
        # "show my meetings" is retrieval unless clearly about "these".
        if not re.search(r"\b(?:these|those|them|the\s+list)\b", text, re.I):
            return False
    return bool(_ANALYTICAL_CAL_RE.search(text))


def is_show_more_events(message: str) -> bool:
    return bool(_SHOW_MORE_CAL_RE.search((message or "").strip()))


def _when(event: dict) -> str:
    start = event.get("start")
    raw = None
    if isinstance(start, dict):
        raw = start.get("dateTime") or start.get("date")
    elif start:
        raw = start
    if not raw:
        return "time unknown"
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        hour12 = dt.hour % 12 or 12
        ampm = "AM" if dt.hour < 12 else "PM"
        return f"{dt.strftime('%a')} {hour12}:{dt.minute:02d} {ampm}"
    except (TypeError, ValueError):
        return str(raw)


def analyze_cached_events(message: str, events: list[dict]) -> str:
    """Subject/title-only analysis — never invents attendee intent."""
    rows = [e for e in (events or []) if isinstance(e, dict)]
    if not rows:
        return "I don't have a recent calendar list in this chat to analyse."
    low = (message or "").lower()
    titles = [
        (e.get("summary") or e.get("title") or "(no title)").strip()
        for e in rows
    ]
    if "conflict" in low:
        # Simple same-start heuristic from metadata only.
        by_start: dict[str, list[str]] = {}
        for e, t in zip(rows, titles):
            key = _when(e)
            by_start.setdefault(key, []).append(t)
        clashes = {k: v for k, v in by_start.items() if len(v) > 1 and k != "time unknown"}
        if not clashes:
            return (
                f"Based on the {len(rows)} events I listed, I don't see overlapping "
                f"start times in that window. (Times only — I haven't re-fetched free/busy.)"
            )
        bits = [f"• {_when_key}: " + "; ".join(v) for _when_key, v in clashes.items()]
        return "Possible overlaps from the listed events:\n" + "\n".join(bits)

    if "free time" in low or "free" in low:
        return (
            f"I have {len(rows)} events in the active window. "
            f"I can check free/busy for a specific day and duration if you name them — "
            f"I won't invent gaps from titles alone."
        )

    if "skip" in low:
        return (
            "From the titles only, lower-urgency candidates might be optional syncs "
            "or FYI-style names — confirm before cancelling anything:\n"
            + "\n".join(f"• {t} ({_when(e)})" for e, t in zip(rows, titles))
        )

    # Default: prioritize by order (listed) with title-only caveat.
    lead = titles[0] if titles else "(none)"
    bullets = "\n".join(
        f"• {t} — {_when(e)}" for e, t in zip(rows[:8], titles[:8])
    )
    return (
        f"Based on the titles in your active list, I'd look at \"{lead}\" first "
        f"(listed order / subject only — not body-level importance):\n{bullets}"
    )


def pagination_honesty(displayed: int) -> str:
    return (
        f"I've shown {displayed} events from the active window in this chat. "
        f"There isn't another page in memory — ask for a different day or search "
        f"if you need a wider set."
    )


def events_from_calendar_context(calendar_ctx: dict | None) -> list[dict]:
    if not isinstance(calendar_ctx, dict):
        return []
    rows = calendar_ctx.get("last_search_results") or []
    return [r for r in rows if isinstance(r, dict)]
