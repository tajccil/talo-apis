"""Registry mapping service keys to connector classes.

This is the only Google-specific lookup. A future provider gets its own registry
module; the core, API, automation, and MCP layers consume connectors through the
generic `get_connector` / capability interface.
"""
from __future__ import annotations

from app.integrations.google.calendar_connector import CalendarConnector
from app.integrations.google.contacts_connector import ContactsConnector
from app.integrations.google.gmail_connector import GmailConnector
from app.integrations.google.maps_connector import MapsConnector
from app.integrations.google.meet_connector import MeetConnector
from app.integrations.google.tasks_connector import TasksConnector
from app.integrations.google.travel_connector import TravelConnector
from app.integrations.google.weather_connector import WeatherConnector

CONNECTOR_CLASSES = {
    "gmail": GmailConnector,
    "contacts": ContactsConnector,
    "calendar": CalendarConnector,
    "tasks": TasksConnector,
    "meet": MeetConnector,
    "maps": MapsConnector,
    "weather": WeatherConnector,
    "travel": TravelConnector,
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
