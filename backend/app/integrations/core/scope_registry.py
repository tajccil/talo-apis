"""Provider-neutral registry of connectable services and their OAuth scopes.

Adding a new provider (Outlook, Slack, ...) later means adding entries here and
a connector class -- the OAuth/token/permission core does not change.

Per-service "connected" status is derived from the union of scopes Google has
granted to the single connected account (incremental authorization).
"""
from __future__ import annotations

from dataclasses import dataclass, field

GOOGLE = "google"

# Scopes used purely to authenticate the user (sign-in). No API data access.
SIGNIN_SCOPES = ["openid", "email", "profile"]

_BASE = "https://www.googleapis.com/auth/"


@dataclass(frozen=True)
class ServiceDefinition:
    key: str
    label: str
    provider: str
    description: str
    requires_oauth: bool
    scopes: list[str] = field(default_factory=list)
    google_apis: list[str] = field(default_factory=list)  # APIs to enable in Cloud Console
    notes: str = ""
    # For non-OAuth services (Maps/Weather): the config/env var holding the
    # server API key. When set but the key is empty, the service is unavailable.
    api_key_env: str = ""


# The connectable services shown as dashboard cards.
SERVICES: dict[str, ServiceDefinition] = {
    "gmail": ServiceDefinition(
        key="gmail",
        label="Gmail",
        provider=GOOGLE,
        description="Search and read email, create drafts. Sending requires explicit approval.",
        requires_oauth=True,
        scopes=[f"{_BASE}gmail.readonly", f"{_BASE}gmail.compose", f"{_BASE}gmail.send"],
        google_apis=["Gmail API"],
        notes="gmail.* are RESTRICTED scopes; public launch needs Google verification + CASA.",
    ),
    "contacts": ServiceDefinition(
        key="contacts",
        label="Google Contacts",
        provider=GOOGLE,
        description="Search and list contacts. Create/edit/delete require explicit approval.",
        requires_oauth=True,
        scopes=[f"{_BASE}contacts", f"{_BASE}contacts.readonly"],
        google_apis=["People API"],
    ),
    "calendar": ServiceDefinition(
        key="calendar",
        label="Google Calendar",
        provider=GOOGLE,
        description="List events and free/busy. Create/update/cancel require explicit approval.",
        requires_oauth=True,
        scopes=[f"{_BASE}calendar.events", f"{_BASE}calendar.readonly"],
        google_apis=["Google Calendar API"],
    ),
    "tasks": ServiceDefinition(
        key="tasks",
        label="Google Tasks",
        provider=GOOGLE,
        description="List task lists and tasks. Create/complete/delete require explicit approval.",
        requires_oauth=True,
        scopes=[f"{_BASE}tasks"],
        google_apis=["Google Tasks API"],
    ),
    "meet": ServiceDefinition(
        key="meet",
        label="Google Meet",
        provider=GOOGLE,
        description="Create Meet links via Calendar events. Shares the Calendar permission.",
        requires_oauth=True,
        scopes=[f"{_BASE}calendar.events"],
        google_apis=["Google Calendar API"],
        notes="Meet links are created through Calendar conferenceData; no separate scope needed.",
    ),
    "maps": ServiceDefinition(
        key="maps",
        label="Google Maps / Places / Routes",
        provider=GOOGLE,
        description="Place search, place details, distances and directions. Uses a server API key.",
        requires_oauth=False,
        scopes=[],
        google_apis=["Places API (New)", "Routes API", "Geocoding API", "Maps JavaScript API"],
        notes="Maps Platform is API-key based and billed to you; it is NOT per-user OAuth data.",
        api_key_env="GOOGLE_MAPS_API_KEY",
    ),
    "weather": ServiceDefinition(
        key="weather",
        label="Weather",
        provider=GOOGLE,
        description="Current conditions and daily forecast for any place. Read-only; uses a server API key.",
        requires_oauth=False,
        scopes=[],
        google_apis=["Weather API", "Places API (New)"],
        notes="Reuses the same GOOGLE_MAPS_API_KEY; enable the Weather API in the Cloud project.",
        api_key_env="GOOGLE_MAPS_API_KEY",
    ),
}


def list_services() -> list[ServiceDefinition]:
    return list(SERVICES.values())


def get_service(key: str) -> ServiceDefinition | None:
    return SERVICES.get(key)


def scopes_for(service_key: str) -> list[str]:
    svc = SERVICES.get(service_key)
    return list(svc.scopes) if svc else []


def required_scopes_for(service_key: str) -> list[str]:
    """The minimum scopes that must be granted for a service to count as connected.

    For services that bundle a read + write scope, granting either the broad or
    read scope is enough to mark "connected"; capability gating is finer-grained
    inside each connector.
    """
    svc = SERVICES.get(service_key)
    if not svc or not svc.requires_oauth:
        return []
    # The first scope is the primary one a connected service must hold.
    return svc.scopes[:1]


def all_known_scopes() -> set[str]:
    known = set(SIGNIN_SCOPES)
    for svc in SERVICES.values():
        known.update(svc.scopes)
    return known
