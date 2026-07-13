"""Provider-agnostic connector lookup.

Each provider owns a registry module mapping service keys to connector classes;
this merges them. Everything above -- the connections API, automation, MCP --
resolves connectors through here and never names a provider.

Service keys are global, so a collision between providers is a programming
error and is raised at import time rather than silently shadowing.
"""
from __future__ import annotations

from app.integrations.google import registry as google_registry
from app.integrations.microsoft import registry as microsoft_registry

_PROVIDER_REGISTRIES = (google_registry, microsoft_registry)


def _build() -> dict:
    merged: dict = {}
    for provider in _PROVIDER_REGISTRIES:
        for key, cls in provider.CONNECTOR_CLASSES.items():
            if key in merged:
                raise RuntimeError(f"Duplicate connector key across providers: {key!r}")
            merged[key] = cls
    return merged


CONNECTOR_CLASSES = _build()


def connector_keys() -> list[str]:
    return list(CONNECTOR_CLASSES.keys())


def get_connector(service_key: str, user):
    cls = CONNECTOR_CLASSES.get(service_key)
    if cls is None:
        return None
    return cls(user)


def all_connectors(user) -> list:
    return [cls(user) for cls in CONNECTOR_CLASSES.values()]
