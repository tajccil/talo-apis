"""Internal tool registry built from connector capabilities.

This is the single source of truth for what the automation engine AND the MCP
server can do. Tool names follow `<connector>_<action>` (e.g. gmail_search_messages).
Each tool is tagged read/write so write tools are always routed through preview +
approval.
"""
from __future__ import annotations

from dataclasses import dataclass

from app.integrations.core.base_connector import READ, WRITE
from app.integrations.core.permission_policy import IntegrationError
from app.integrations.google import registry
from app.integrations.google.schemas import capability_to_json_schema


@dataclass(frozen=True)
class ToolSpec:
    name: str
    connector_key: str
    action: str
    mode: str  # "read" | "write"
    description: str
    input_schema: dict

    @property
    def requires_confirmation(self) -> bool:
        return self.mode == WRITE


def catalog() -> list[ToolSpec]:
    specs: list[ToolSpec] = []
    for connector_key, cls in registry.CONNECTOR_CLASSES.items():
        for cap in cls.CAPABILITIES:
            specs.append(
                ToolSpec(
                    name=f"{connector_key}_{cap['name']}",
                    connector_key=connector_key,
                    action=cap["name"],
                    mode=cap["mode"],
                    description=cap["description"],
                    input_schema=capability_to_json_schema(cap),
                )
            )
    return specs


_INDEX = {spec.name: spec for spec in catalog()}


def get_spec(name: str) -> ToolSpec | None:
    return _INDEX.get(name)


def _connector_for(spec: ToolSpec, user):
    return registry.get_connector(spec.connector_key, user)


def run_read(user, name: str, params: dict | None = None) -> dict:
    spec = get_spec(name)
    if spec is None:
        raise IntegrationError(f"Unknown tool '{name}'.")
    if spec.mode != READ:
        raise IntegrationError(f"Tool '{name}' is not read-only; use prepare_write/execute_write.")
    return _connector_for(spec, user).execute_read_action(spec.action, params or {})


def prepare_write(user, name: str, params: dict | None = None) -> dict:
    spec = get_spec(name)
    if spec is None:
        raise IntegrationError(f"Unknown tool '{name}'.")
    if spec.mode != WRITE:
        raise IntegrationError(f"Tool '{name}' is not a write tool.")
    return _connector_for(spec, user).prepare_write_action(spec.action, params or {})


def execute_write(user, name: str, params: dict | None = None, confirmed: bool = False) -> dict:
    spec = get_spec(name)
    if spec is None:
        raise IntegrationError(f"Unknown tool '{name}'.")
    if spec.mode != WRITE:
        raise IntegrationError(f"Tool '{name}' is not a write tool.")
    return _connector_for(spec, user).execute_approved_action(spec.action, params or {}, confirmed=confirmed)
