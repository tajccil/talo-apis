"""Structured per-turn pipeline trace for automation collect.

Every stage of User → Intent → Entities → Tool → Result → Response is recorded
so misroutes can be diagnosed without phrase-level guesswork. Never raises;
never mutates routing decisions.
"""
from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger("app.automation.pipeline")


class PipelineTrace:
    """Accumulate one turn's routing/execution debug fields, then emit once."""

    __slots__ = ("_fields",)

    def __init__(self, message: str = "") -> None:
        self._fields: dict[str, Any] = {"user_message": (message or "")[:300]}

    def set(self, **kwargs: Any) -> None:
        for k, v in kwargs.items():
            if v is not None:
                self._fields[k] = v

    def emit(self) -> dict[str, Any]:
        try:
            log.info(
                "pipeline message=%r intent=%s tool=%s entities=%s args=%s "
                "reply=%s empty=%s candidates=%s",
                self._fields.get("user_message"),
                self._fields.get("selected_intent"),
                self._fields.get("selected_tool"),
                self._fields.get("entities"),
                self._fields.get("tool_args"),
                self._fields.get("reply_kind"),
                not bool((self._fields.get("final_response") or "").strip()),
                self._fields.get("intent_candidates"),
            )
        except Exception:  # noqa: BLE001
            pass
        return dict(self._fields)
