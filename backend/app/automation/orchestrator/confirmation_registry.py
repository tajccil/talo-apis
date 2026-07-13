"""Which orchestrator tasks pause for explicit user confirmation.

Every write tool already goes through preview -> approve in the single-task
flow (``execution_policy.py``) — ALL writes require it there. The orchestrator
runs many tasks automatically in one go, so it needs a finer distinction:
routine writes (create/draft/remind) auto-run, but destructive or
externally-visible ones (delete/cancel/send-to-outsiders) still pause for a
human to confirm, matching how the user described this feature.

A tool is "sensitive" by its action-name SUFFIX, not by connector — the same
rule applies whether it's a Google or Microsoft tool (e.g. both
``calendar_cancel_event`` and ``outlook_calendar_cancel_event`` end in
``cancel_event``). Kept as a small, hand-editable table rather than baked into
the engine, so it can be retuned later without touching orchestration logic.
"""
from __future__ import annotations

# Action-name suffixes that always require confirmation before the
# orchestrator will run them, even though the task can be fully auto-filled.
SENSITIVE_ACTION_SUFFIXES: tuple[str, ...] = (
    "cancel_event",
    "delete_task",
    "delete_contact",
    "delete_page",
    "delete_message",
    "delete_file",
)


def is_sensitive(tool_name: str | None) -> bool:
    if not tool_name:
        return False
    return any(tool_name.endswith(suffix) for suffix in SENSITIVE_ACTION_SUFFIXES)
