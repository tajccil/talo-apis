"""Builds MCP tool definitions from the SAME internal tool registry the REST API
and automation engine use, so MCP cannot bypass permission/confirmation policy.

Naming:
- read tools          -> "<connector>_<action>"            (execute immediately)
- write tools (two)   -> "<connector>_prepare_<action>"    (preview, no changes)
                         "<connector>_<action>_approved"   (executes; needs confirm=true)
"""
from __future__ import annotations

from app.automation import tool_registry
from app.integrations.core.base_connector import READ


def _approved_schema(base: dict) -> dict:
    props = dict(base.get("properties", {}))
    props["confirm"] = {"type": "boolean", "description": "Must be true to execute this write action."}
    return {"type": "object", "properties": props, "required": ["confirm"], "additionalProperties": True}


def mcp_tool_specs() -> list[dict]:
    specs: list[dict] = []
    for spec in tool_registry.catalog():
        if spec.mode == READ:
            specs.append({
                "name": spec.name,
                "description": f"[read-only] {spec.description}",
                "inputSchema": spec.input_schema,
                "kind": "read",
                "tool": spec.name,
                "connector": spec.connector_key,
            })
        else:
            specs.append({
                "name": f"{spec.connector_key}_prepare_{spec.action}",
                "description": f"[preview, makes no changes] {spec.description}",
                "inputSchema": spec.input_schema,
                "kind": "prepare",
                "tool": spec.name,
                "connector": spec.connector_key,
            })
            specs.append({
                "name": f"{spec.connector_key}_{spec.action}_approved",
                "description": f"[confirmation-required] Executes: {spec.description}. Pass confirm=true.",
                "inputSchema": _approved_schema(spec.input_schema),
                "kind": "approved",
                "tool": spec.name,
                "connector": spec.connector_key,
            })
    return specs


def build_tools_for(connector_key: str) -> list[dict]:
    return [t for t in mcp_tool_specs() if t["connector"] == connector_key]


def dispatch(name: str, arguments: dict | None, user) -> dict:
    entry = {t["name"]: t for t in mcp_tool_specs()}.get(name)
    if entry is None:
        raise ValueError(f"Unknown MCP tool '{name}'.")
    args = dict(arguments or {})
    if entry["kind"] == "read":
        return tool_registry.run_read(user, entry["tool"], args)
    if entry["kind"] == "prepare":
        return tool_registry.prepare_write(user, entry["tool"], args)
    confirm = bool(args.pop("confirm", False))
    return tool_registry.execute_write(user, entry["tool"], args, confirmed=confirm)
