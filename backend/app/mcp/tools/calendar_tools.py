"""Calendar MCP tool definitions (derived from the shared tool registry)."""
from app.mcp.tools.common import build_tools_for


def tools() -> list[dict]:
    return build_tools_for("calendar")
