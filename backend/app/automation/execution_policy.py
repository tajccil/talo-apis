"""Decides how a tool call must be executed: read-now vs preview-then-approve.

Write tools NEVER execute without `confirmed=True`. This module is the single
place that encodes that rule so the REST API, automation runner, and MCP server
all behave identically.
"""
from __future__ import annotations

from app.automation import tool_registry
from app.integrations.core.base_connector import READ, WRITE
from app.integrations.core.permission_policy import ConfirmationRequiredError, IntegrationError


def classify(tool_name: str) -> str:
    spec = tool_registry.get_spec(tool_name)
    if spec is None:
        raise IntegrationError(f"Unknown tool '{tool_name}'.")
    return spec.mode


def requires_confirmation(tool_name: str) -> bool:
    return classify(tool_name) == WRITE


def run(user, tool_name: str, params: dict | None = None, confirmed: bool = False) -> dict:
    """Single entry point used by API and automation runner.

    - read tools: execute immediately, return {mode: 'read', result}.
    - write tools, not confirmed: return {mode: 'write', requires_confirmation, preview}.
    - write tools, confirmed: execute, return {mode: 'write', executed, result}.
    """
    mode = classify(tool_name)
    if mode == READ:
        return {"mode": READ, "tool": tool_name, "result": tool_registry.run_read(user, tool_name, params)}

    if not confirmed:
        envelope = tool_registry.prepare_write(user, tool_name, params)
        return {"mode": WRITE, "tool": tool_name, "requires_confirmation": True, **envelope}

    result = tool_registry.execute_write(user, tool_name, params, confirmed=True)
    return {"mode": WRITE, "tool": tool_name, "executed": True, "requires_confirmation": True, "result": result}


def require_confirmed(tool_name: str, confirmed: bool) -> None:
    if requires_confirmation(tool_name) and not confirmed:
        raise ConfirmationRequiredError(f"Tool '{tool_name}' requires explicit user confirmation.")
