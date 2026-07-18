"""Which (service_key, resource) sync sources are eligible for a user right now.

A source is eligible when its connector declares ``SYNC_SOURCES`` AND the user
has that service connected with its required scope. We rely on
``permission_policy.has_service`` for the scope check — it already verifies the
service's gating read scope is granted, which is exactly what a read-only sync
needs — rather than re-matching the (short) ``requires_scope`` names against the
(full-URI) granted scopes.
"""
from __future__ import annotations

from app.integrations.core import permission_policy as pp
from app.integrations.core import registry as core_registry


def eligible_sources(user) -> list[tuple[str, str]]:
    """Return ``[(service_key, resource), ...]`` the user can currently sync.

    Scans the MERGED connector registry (Microsoft + Google), so any connector
    that declares ``SYNC_SOURCES`` and is connected for the user participates —
    Outlook Mail/Calendar/Contacts/To Do/OneNote and Gmail/Google Calendar alike.
    """
    out: list[tuple[str, str]] = []
    for service_key, cls in core_registry.CONNECTOR_CLASSES.items():
        sources = getattr(cls, "SYNC_SOURCES", None)
        if not sources:
            continue
        if not pp.has_service(user, service_key):
            continue
        for src in sources:
            resource = src.get("resource")
            if resource:
                out.append((service_key, resource))
    return out
