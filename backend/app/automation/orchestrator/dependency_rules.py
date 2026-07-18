"""Tool-category ordering rules + cross-task context passing.

Dependencies are inferred by tool CATEGORY (derived from the tool name, which
already embeds the action — see ``category()``), not by exact tool name, so
the same rules apply whether a task routes to Google or Microsoft. This is
what lets a brand-new connector slot in later with zero orchestration changes:
as long as its tool name follows the ``<connector>_<action>`` convention
(``tool_registry.py``), ``category()`` picks it up automatically (or it falls
into "other", which has no inferred dependencies — safe, if slightly less
smart, default).
"""
from __future__ import annotations


def category(tool: str | None) -> str:
    tool = tool or ""
    if "create_meeting" in tool:
        return "meeting_create"
    if "create_event" in tool:
        return "calendar_create"
    if "update_event" in tool:
        return "calendar_update"
    if "cancel_event" in tool:
        return "calendar_cancel"
    if tool.endswith("send_message") and ("mail" in tool or tool.startswith("gmail")):
        return "mail_send"
    # Unreachable since Gmail's create_draft was removed (read-only rework) and
    # Outlook never had one -- left in case a future mail provider adds drafts.
    if tool.endswith("create_draft"):
        return "mail_draft"
    if tool.endswith("send_channel_message") or tool.endswith("send_chat_message"):
        return "chat_notify"
    if tool.endswith("create_task"):
        return "task_create"
    if tool.endswith("create_contact"):
        return "contact_create"
    if tool.endswith("create_page"):
        return "note_create"
    return "other"


# category -> the categories it must wait for, IF they're present in the same
# plan (a mail_send with no calendar task alongside it has no dependency at
# all — this only wires up ordering when both halves are actually requested).
_CATEGORY_DEPENDS_ON: dict[str, tuple[str, ...]] = {
    "calendar_update": ("calendar_create", "meeting_create"),
    "mail_send": ("calendar_create", "meeting_create", "calendar_update"),
    "mail_draft": ("calendar_create", "meeting_create", "calendar_update"),
    "chat_notify": ("calendar_create", "meeting_create", "calendar_update"),
    # A "remind me before X" task usually needs X's time to compute the
    # reminder — treat it the same as the notify/mail categories.
    "task_create": ("calendar_create", "meeting_create"),
}

# Result keys (checked in this order) that carry a joinable meeting URL,
# across every connector that can create one.
_MEETING_LINK_KEYS = ("meeting_url", "teams_join_url", "hangout_link")


def infer_dependencies(tasks: list[dict]) -> None:
    """Mutate each task dict's ``depends_on`` in place."""
    by_category: dict[str, list[str]] = {}
    for t in tasks:
        by_category.setdefault(category(t.get("tool")), []).append(t["id"])

    for t in tasks:
        cat = category(t.get("tool"))
        deps = set(t.get("depends_on") or [])
        for dep_category in _CATEGORY_DEPENDS_ON.get(cat, ()):
            deps.update(by_category.get(dep_category, ()))
        deps.discard(t["id"])
        t["depends_on"] = sorted(deps)


def meeting_link_from_result(result: dict | None) -> str | None:
    if not isinstance(result, dict):
        return None
    for key in _MEETING_LINK_KEYS:
        value = result.get(key)
        if value:
            return value
    return None


def _event_summary_line(dep_task: dict) -> str | None:
    result = dep_task.get("result") or {}
    payload = dep_task.get("payload") or {}
    title = result.get("title") or payload.get("title")
    start = result.get("start") or payload.get("start")
    if not title and not start:
        return None
    when = f" on {start}" if start else ""
    return f"{title or 'The meeting'}{when}"


def augment_with_upstream_context(task: dict, tasks_by_id: dict[str, dict]) -> None:
    """Fold completed calendar/meeting upstream results into a mail/chat task's
    body text, so "email the agenda" or "notify the team" actually carries the
    real event time + meeting link — not a guess, and not a fragile
    placeholder the LLM had to invent before the meeting even existed.
    """
    cat = category(task.get("tool"))
    if cat not in ("mail_send", "mail_draft", "chat_notify"):
        return

    lines: list[str] = []
    for dep_id in task.get("depends_on") or []:
        dep = tasks_by_id.get(dep_id)
        if not dep or dep.get("status") != "done":
            continue
        if category(dep.get("tool")) not in ("calendar_create", "meeting_create", "calendar_update"):
            continue
        summary = _event_summary_line(dep)
        if summary:
            lines.append(summary)
        link = meeting_link_from_result(dep.get("result"))
        if link:
            lines.append(f"Join link: {link}")

    if not lines:
        return
    field = "content" if cat == "chat_notify" else "body"
    collected = task.setdefault("collected", {})
    existing = (collected.get(field) or "").strip()
    detail_block = "\n".join(dict.fromkeys(lines))  # de-dup, preserve order
    collected[field] = f"{existing}\n\n{detail_block}".strip() if existing else detail_block
