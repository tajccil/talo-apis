"""Decides whether one chat message names one action or several.

A thin wrapper around ``llm_extractor.analyze_intents`` — kept as its own
module so ``engine``/``task_planner`` depend on "the intent analyzer" as a
concept, not directly on the LLM layer.
"""
from __future__ import annotations

from app.automation import llm_extractor


def analyze(config, message: str, history: str | None = None) -> list[dict]:
    """Always returns at least one item: ``[{"summary": str, "entities": dict}]``.

    Exactly one item means "not a multi-task message" — the caller should use
    the existing single-intent ``collect_service.collect()`` flow instead of
    starting an orchestration run. This also degrades gracefully wherever
    ``llm_extractor`` itself would: no Gemini key configured, network failure,
    unparseable output — every case falls back to treating the message as one
    task, exactly like the current behavior.
    """
    items = llm_extractor.analyze_intents(config, message, history=history)
    if items:
        return items
    return [{"summary": message, "entities": {}}]
