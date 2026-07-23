"""Execute the intended action when a Daily Brief suggestion is Accepted.

Does not add a new router. Reuses ``collect_service.collect`` (phrase path)
or ``tool_registry.run_read`` (explicit read tool + params in metadata).

Write tools are never auto-run from Accept — those stay in chat confirmation.
"""
from __future__ import annotations

import logging

from app.automation import collect_service, tool_registry

log = logging.getLogger(__name__)

# Default chat phrases by rule ``source``. Prefer metadata.phrase / metadata.tool
# when the rule sets them. All defaults are READ / list style.
_SOURCE_PHRASES: dict[str, str] = {
    "gmail_time_sensitive": "Show unread emails",
    "calendar_schedule": "What do I have on my calendar today?",
    "tasks_due": "List my overdue tasks",
    "travel_time": "What do I have on my calendar today?",
    "weather_context": "What's the weather?",
}


def resolve_action(suggestion) -> dict | None:
    """Map a saved suggestion to an executable action, or ``None``."""
    meta = suggestion.metadata if isinstance(getattr(suggestion, "metadata", None), dict) else {}
    meta = meta or {}

    link = meta.get("meeting_link")
    if link:
        return {"kind": "open_link", "url": link}

    tool = meta.get("tool")
    params = meta.get("params")
    if tool and isinstance(params, dict):
        return {"kind": "tool", "tool": tool, "params": params}

    phrase = meta.get("phrase") or _SOURCE_PHRASES.get(getattr(suggestion, "source", None) or "")
    if phrase:
        return {"kind": "phrase", "phrase": phrase}
    return None


def run_action(user, config: dict, suggestion) -> dict:
    """Run the resolved action. Always returns a small JSON-safe dict."""
    action = resolve_action(suggestion)
    if action is None:
        return {"ok": False, "reason": "no_executable_action"}

    if action["kind"] == "open_link":
        return {
            "ok": True,
            "kind": "open_link",
            "url": action["url"],
            "message": "Open the meeting link to join.",
        }

    if action["kind"] == "tool":
        tool = action["tool"]
        spec = tool_registry.get_spec(tool)
        if spec is None:
            return {"ok": False, "reason": "unknown_tool", "tool": tool}
        if getattr(spec, "mode", None) != "read":
            # Never silently mutate calendar/mail/tasks from Accept.
            return {"ok": False, "reason": "write_requires_chat", "tool": tool}
        try:
            result = tool_registry.run_read(user, tool, action["params"])
        except Exception as exc:  # noqa: BLE001 — surface cleanly to the client
            log.warning("suggestion_execution tool failed tool=%s", tool, exc_info=True)
            return {"ok": False, "reason": "tool_failed", "tool": tool, "message": str(exc)}
        return {"ok": True, "kind": "tool", "tool": tool, "result": result}

    phrase = action["phrase"]
    try:
        out = collect_service.collect(user, config, phrase, state=None)
    except Exception as exc:  # noqa: BLE001
        log.warning("suggestion_execution collect failed phrase=%r", phrase, exc_info=True)
        return {"ok": False, "reason": "collect_failed", "phrase": phrase, "message": str(exc)}

    message = out.get("message") or out.get("ask") or ""
    return {
        "ok": True,
        "kind": "phrase",
        "phrase": phrase,
        "reply": out.get("reply"),
        "message": message,
        "tool": out.get("tool"),
        "intent": out.get("intent"),
        "matched": out.get("matched"),
        "complete": out.get("complete"),
        "result": (
            out.get("result")
            or out.get("email_result")
            or out.get("events")
            or out.get("tasks")
        ),
    }


_INCOMPLETE_REPLIES = frozenset({
    "not_connected", "unavailable", "empty_guard", "clarify_provider",
})


def should_complete(execution: dict | None) -> bool:
    """True when Accept's action ran far enough to mark the suggestion completed."""
    if not isinstance(execution, dict) or not execution.get("ok"):
        return False
    kind = execution.get("kind")
    if kind in ("open_link", "tool"):
        return True
    if kind == "phrase":
        return execution.get("reply") not in _INCOMPLETE_REPLIES
    return False
