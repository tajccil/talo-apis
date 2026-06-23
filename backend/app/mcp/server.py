"""Optional MCP server exposing the same tools as the REST/automation layers.

Design guarantees:
- Feature-flagged by GOOGLE_MCP_ENABLED.
- Reuses the internal tool_registry + execution_policy, so confirmation rules and
  permission/scope checks are identical to the web app.
- Identifies the user via a GAH app session JWT in env GAH_SESSION_TOKEN
  (the same short token the web app issues). It NEVER accepts Google refresh
  tokens from the client, and only ever acts as that one user -> no cross-user
  access.
- Tools carry strict JSON input schemas; write tools are split into a no-op
  "prepare" tool and a confirmation-required "..._approved" tool.

Run:  GOOGLE_MCP_ENABLED=true GAH_SESSION_TOKEN=<jwt> python -m app.mcp.server
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid

import mcp.types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from app import create_app
from app.auth.session import decode_session_token
from app.extensions import db
from app.integrations.google import registry as connector_registry
from app.mcp.tools import (
    calendar_tools,
    contacts_tools,
    gmail_tools,
    maps_tools,
    meet_tools,
    tasks_tools,
)
from app.mcp.tools.common import dispatch
from app.models import User

flask_app = create_app()
server = Server("google-automation-hub")

APPROVAL_POLICY = (
    "Read tools return data immediately. Write tools never change anything until a "
    "'..._approved' tool is called with confirm=true. The 'prepare' tools only produce "
    "a preview. All actions are scoped to the single authenticated user and audited."
)


def _all_tool_specs() -> list[dict]:
    specs: list[dict] = []
    for module in (gmail_tools, contacts_tools, calendar_tools, tasks_tools, meet_tools, maps_tools):
        specs.extend(module.tools())
    return specs


def _resolve_user_id() -> uuid.UUID | None:
    token = os.environ.get("GAH_SESSION_TOKEN")
    if not token:
        return None
    with flask_app.app_context():
        data = decode_session_token(token)
    if not data:
        return None
    try:
        return uuid.UUID(str(data["sub"]))
    except (ValueError, KeyError):
        return None


_USER_ID = _resolve_user_id()


def _load_user():
    if _USER_ID is None:
        raise RuntimeError(
            "No authenticated user. Set GAH_SESSION_TOKEN to a valid Google Automation Hub "
            "session token (issued after signing in)."
        )
    user = db.session.get(User, _USER_ID)
    if user is None:
        raise RuntimeError("Session user not found.")
    return user


@server.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(name=spec["name"], description=spec["description"], inputSchema=spec["inputSchema"])
        for spec in _all_tool_specs()
    ]


@server.call_tool()
async def call_tool(name: str, arguments: dict | None) -> list[types.TextContent]:
    with flask_app.app_context():
        try:
            user = _load_user()
            result = dispatch(name, arguments, user)
            return [types.TextContent(type="text", text=json.dumps(result, default=str, indent=2))]
        except Exception as exc:  # surfaced to the MCP client as an error payload
            return [types.TextContent(type="text", text=json.dumps({"error": str(exc)}))]


@server.list_resources()
async def list_resources() -> list[types.Resource]:
    return [
        types.Resource(uri="gah://connection-status", name="Connection status",
                       description="Which Google services the user has connected.", mimeType="application/json"),
        types.Resource(uri="gah://capabilities", name="Enabled capabilities",
                       description="All available tools and their read/write mode.", mimeType="application/json"),
        types.Resource(uri="gah://approval-policy", name="Approval policy",
                       description="How write actions are gated.", mimeType="text/plain"),
    ]


@server.read_resource()
async def read_resource(uri) -> str:
    uri = str(uri)
    if uri == "gah://approval-policy":
        return APPROVAL_POLICY
    with flask_app.app_context():
        user = _load_user()
        if uri == "gah://connection-status":
            cards = [c.connection_status() for c in connector_registry.all_connectors(user)]
            return json.dumps({"connections": cards}, default=str, indent=2)
        if uri == "gah://capabilities":
            return json.dumps({"tools": [
                {"name": s["name"], "kind": s["kind"], "tool": s["tool"]} for s in _all_tool_specs()
            ]}, indent=2)
    raise ValueError(f"Unknown resource: {uri}")


async def _main() -> None:
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def main() -> None:
    if not flask_app.config.get("GOOGLE_MCP_ENABLED"):
        print("MCP server is disabled. Set GOOGLE_MCP_ENABLED=true to enable it.", file=sys.stderr)
        sys.exit(0)
    asyncio.run(_main())


if __name__ == "__main__":
    main()
