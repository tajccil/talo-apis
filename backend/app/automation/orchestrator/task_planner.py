"""Turns each sub-task descriptor from the intent analyzer into a task node.

Reuses the exact same routing/extraction machinery a single-message turn uses
(``collect_service.detect_tool_for_text`` / ``route_tool_for_provider`` /
``extract_fields_for_task``) — a sub-task's ``summary`` is treated as if it
were its own one-line message, so every deterministic rule, Google/Microsoft
twin-routing decision, and slot-filler already battle-tested by the
single-intent flow applies here unchanged.

Deliberately does NOT ask follow-up questions for missing fields — the whole
point of this feature is that the user never has to run each action
separately. A task that's still missing required fields once its dependencies
have resolved (see ``engine.py``) is reported as a clear failure instead.
"""
from __future__ import annotations

import uuid

from app.automation import collect_service, intent_schemas, tool_registry
from app.automation.orchestrator import confirmation_registry
from app.integrations.core import permission_policy as pp

# Canonical entity keys the intent analyzer is instructed to use
# (``llm_extractor._ANALYZE_SYSTEM``) — these map 1:1 onto IntentSchema field
# names, so no fuzzy translation table is needed.
_ENTITY_FIELD_NAMES = {
    "title", "startDate", "startTime", "endTime", "duration", "location",
    "attendees", "to", "subject", "body", "content", "query", "notes",
}


def _new_task(summary: str, **kwargs) -> dict:
    base = {
        "id": uuid.uuid4().hex[:10],
        "summary": summary,
        "intent": None,
        "tool": None,
        "depends_on": [],
        "collected": {},
        "payload": None,
        "status": "pending",
        "result": None,
        "error": None,
        "sensitive": False,
        "confirmed": False,
    }
    base.update(kwargs)
    return base


def build_tasks(user, config, items: list[dict], history: str | None = None,
                preferred: str | None = None) -> list[dict]:
    """One task dict per analyzer item. Never raises — an item that can't be
    routed becomes a task that's already ``status: "failed"`` with a clear
    ``error``, so it shows up in the summary instead of derailing the plan.
    """
    tasks: list[dict] = []
    for item in items:
        summary = (item.get("summary") or "").strip()
        if not summary:
            continue
        entities = item.get("entities") or {}

        tool = collect_service.detect_tool_for_text(config, summary, history=history)

        # Recall sub-task: answered from the knowledge base, not a connector tool
        # (no schema/registry lookup). Its answer is available as context to
        # dependent write tasks (e.g. "summarise what John asked, then reply").
        if tool == "knowledge_query":
            tasks.append(_new_task(summary, intent="knowledge_query", tool="knowledge_query"))
            continue

        tool, _ask_provider = collect_service.route_tool_for_provider(user, tool, summary, preferred=preferred)

        # Gmail is strictly read-only -- see the matching guard in
        # collect_service._collect_impl for why the schema/routing entry still
        # exists (Outlook Mail's send twin is derived from it), and for why
        # `tool_registry.get_spec("gmail_send_message")` returning None makes
        # the normal `spec and not pp.has_service(...)` check below a silent
        # no-op rather than a "not connected" failure. Handle both outcomes
        # explicitly here instead of falling through to that.
        if tool == "gmail_send_message":
            if pp.has_service(user, "gmail"):
                tasks.append(_new_task(
                    summary, intent="send_email", tool=tool, status="failed",
                    error="Gmail is connected read-only here — I can't send or draft from it. "
                          "Connect Outlook Mail if you'd like to send email from there.",
                ))
            else:
                tasks.append(_new_task(
                    summary, intent="send_email", tool=tool, status="failed",
                    error="Gmail isn't connected yet — connect it from the Dashboard, then try again.",
                ))
            continue

        schema = intent_schemas.for_tool(tool) if tool else None

        if schema is None:
            tasks.append(_new_task(
                summary, status="failed",
                error=f"I couldn't match \"{summary}\" to anything I can do yet.",
            ))
            continue

        spec = tool_registry.get_spec(schema.tool)
        if spec and not pp.has_service(user, spec.connector_key):
            tasks.append(_new_task(
                summary, intent=schema.intent, tool=schema.tool,
                status="failed",
                error=f"{spec.connector_key.replace('_', ' ').title()} isn't connected yet — "
                      "connect it from the Dashboard, then try again.",
                sensitive=confirmation_registry.is_sensitive(schema.tool),
            ))
            continue

        # Seed straight from the analyzer's structured entities (cheap, no
        # extra LLM round trip)...
        collected: dict = {
            name: value for name, value in entities.items()
            if name in _ENTITY_FIELD_NAMES and value not in (None, "", [], {})
        }
        # ...then run the schema's normal extractor over the task's own
        # summary text, exactly like a single-message turn, to catch anything
        # the entity extraction missed or normalise it properly (dates,
        # durations, email lists).
        updates = collect_service.extract_fields_for_task(config, schema, collected, summary, history=history)
        for name, value in (updates or {}).items():
            if value not in (None, "", [], {}):
                collected[name] = value

        # The orchestrator runs in one shot with no interactive follow-ups, so a
        # Meet seeded with at least one invitee is done collecting attendees --
        # close the optional "anyone else?" round so is_complete can pass (an
        # interactive turn closes it when the user replies "no").
        if schema.intent == "create_meeting" and collected.get("attendees"):
            collected["attendees_done"] = True

        tasks.append(_new_task(
            summary, intent=schema.intent, tool=schema.tool, collected=collected,
            sensitive=confirmation_registry.is_sensitive(schema.tool),
        ))
    return tasks
