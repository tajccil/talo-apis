"""Helpers to turn connector capability descriptors into JSON Schemas.

Used by the MCP server to expose strict input schemas, and by the automation
tool registry for validation/documentation. Kept intentionally permissive
(strings) since Google action params are mostly free-form text/ISO dates.
"""
from __future__ import annotations

_LIST_HINTS = ("[", "list", "emails", "ids")
_BOOL_HINTS = ("bool",)
_INT_HINTS = ("int", "number", "<=")


def _infer_type(hint: str) -> dict:
    h = (hint or "").lower()
    if any(x in h for x in _LIST_HINTS):
        return {"type": "array", "items": {"type": "string"}}
    if any(x in h for x in _BOOL_HINTS):
        return {"type": "boolean"}
    if any(x in h for x in _INT_HINTS):
        return {"type": "integer"}
    return {"type": "string"}


def capability_to_json_schema(capability: dict) -> dict:
    properties = {}
    for name, hint in (capability.get("params") or {}).items():
        prop = _infer_type(hint)
        prop["description"] = hint
        properties[name] = prop
    return {
        "type": "object",
        "properties": properties,
        "additionalProperties": True,
    }
