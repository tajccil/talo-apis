"""Registry mapping service keys to Microsoft connector classes.

Mirrors ``integrations/google/registry.py``. The core registry merges the two.
"""
from __future__ import annotations

from app.integrations.microsoft.microsoft_teams_connector import MicrosoftTeamsConnector
from app.integrations.microsoft.microsoft_todo_connector import MicrosoftTodoConnector
from app.integrations.microsoft.onenote_connector import OneNoteConnector
from app.integrations.microsoft.outlook_calendar_connector import OutlookCalendarConnector
from app.integrations.microsoft.outlook_contacts_connector import OutlookContactsConnector
from app.integrations.microsoft.outlook_mail_connector import OutlookMailConnector

CONNECTOR_CLASSES = {
    "outlook_calendar": OutlookCalendarConnector,
    "outlook_mail": OutlookMailConnector,
    "outlook_contacts": OutlookContactsConnector,
    "microsoft_todo": MicrosoftTodoConnector,
    "onenote": OneNoteConnector,
    "microsoft_teams": MicrosoftTeamsConnector,
}


def connector_keys() -> list[str]:
    return list(CONNECTOR_CLASSES.keys())


def get_connector(service_key: str, user):
    cls = CONNECTOR_CLASSES.get(service_key)
    if cls is None:
        return None
    return cls(user)


def all_connectors(user) -> list:
    return [cls(user) for cls in CONNECTOR_CLASSES.values()]
