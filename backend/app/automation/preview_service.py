"""Generates structured, side-effect-free previews for write tools so the UI can
show the user exactly what will happen before they approve.
"""
from __future__ import annotations

from app.automation import tool_registry
from app.integrations.core.base_connector import WRITE
from app.integrations.core.permission_policy import IntegrationError


def generate(user, tool_name: str, params: dict | None = None) -> dict:
    spec = tool_registry.get_spec(tool_name)
    if spec is None:
        raise IntegrationError(f"Unknown tool '{tool_name}'.")
    if spec.mode != WRITE:
        # Read tools have nothing to confirm.
        return {"tool": tool_name, "requires_confirmation": False,
                "message": "This is a read-only action and needs no confirmation."}
    return tool_registry.prepare_write(user, tool_name, params or {})
