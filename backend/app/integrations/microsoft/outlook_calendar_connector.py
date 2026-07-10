"""Outlook Calendar as a first-class connector.

Wraps the read-only Graph calls in ``calendar_connector`` in the same
``BaseConnector`` contract the Google services use, so the dashboard, the
connections API, and the automation tool registry treat Outlook exactly like
Gmail or Google Calendar -- no provider special-casing above this layer.

Read-only by design: there are no write capabilities to preview or approve.
"""
from __future__ import annotations

from app.integrations.core import permission_policy as pp
from app.integrations.core.base_connector import READ, BaseConnector
from app.integrations.microsoft import calendar_connector as graph
from app.integrations.microsoft.graph_client import GraphClient

MICROSOFT = "microsoft"


class MicrosoftConnector(BaseConnector):
    """Provider base: Graph speaks plain `requests`, so the generic error
    translation in BaseConnector already covers it."""

    provider = MICROSOFT
    provider_label = "Microsoft"

    def _graph(self) -> GraphClient:
        """A GraphClient bound to this user's connected, in-scope account.

        Raises NotConnected/MissingScope before any HTTP is attempted, so every
        connector shares one authorization gate.
        """
        account = pp.require_connected_service(self.user, self.service_key)
        return GraphClient(account, self.service_key)


class OutlookCalendarConnector(MicrosoftConnector):
    key = "outlook_calendar"
    label = "Outlook Calendar"
    service_key = "outlook_calendar"

    CAPABILITIES = [
        {
            "name": "list_events",
            "mode": READ,
            "description": "List Outlook calendar events in a time window.",
            "params": {
                "start": "ISO 8601 datetime (default: now)",
                "end": "ISO 8601 datetime (default: now + 7 days)",
            },
        },
    ]

    def read_list_events(self, params: dict) -> dict:
        account = pp.require_connected_service(self.user, self.service_key)
        events = graph.list_events(account, params.get("start"), params.get("end"))
        return {"events": events, "count": len(events)}
