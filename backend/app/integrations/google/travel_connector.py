"""Travel planner connector — a composite READ tool.

Unlike the other connectors it owns no Google endpoint of its own: it orchestrates
the Maps, Weather and Calendar connectors (via :mod:`app.travel.travel_planner`)
into one "when should I leave?" answer. It is API-key gated like Maps/Weather
because the route + weather legs always need ``GOOGLE_MAPS_API_KEY``; calendar
anchoring is best-effort on top.
"""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import current_app

from app.integrations.core.base_connector import READ, GoogleConnector
from app.integrations.core.permission_policy import MapsNotConfiguredError
from app.travel import travel_planner


class TravelConnector(GoogleConnector):
    key = "travel"
    label = "Travel planner"
    service_key = "travel"

    CAPABILITIES = [
        {"name": "plan_trip", "mode": READ,
         "description": "Plan a trip end-to-end: combine the user's current location, live "
                        "traffic, the route, and weather into a friendly recommendation with a "
                        "'leave by' time. Use this for 'take me to X', 'navigate home', "
                        "'when should I leave', 'how's my commute', 'can I reach before my "
                        "meeting'. If no destination is given it anchors to the user's next "
                        "calendar event that has a location.",
         "params": {"destination": "where to go (address / place / 'lat,lng'); optional if "
                                    "anchoring to the next calendar event",
                    "origin": "optional start point; defaults to the user's live location",
                    "arrive_by": "optional ISO 8601 time the user must arrive by",
                    "travel_mode": "DRIVE|WALK|BICYCLE|TRANSIT (default DRIVE)",
                    "timezone": "optional IANA tz for clock times in the reply"}},
    ]

    # Composite, API-key based — mirror Maps/Weather's OAuth-free behaviour.
    def _api_key(self) -> str:
        key = current_app.config.get("GOOGLE_MAPS_API_KEY")
        if not key:
            raise MapsNotConfiguredError(
                "GOOGLE_MAPS_API_KEY is not configured (the travel planner needs it for routing)."
            )
        return key

    def validate_permissions(self, action: str | None = None) -> None:
        self._api_key()

    def connection_status(self) -> dict:
        configured = bool(current_app.config.get("GOOGLE_MAPS_API_KEY"))
        return {
            "service": "travel",
            "label": self.label,
            "description": "Calendar-aware travel planning (route + traffic + weather).",
            "provider": self.provider,
            "requires_oauth": False,
            "connected": configured,
            "status": "available" if configured else "not_configured",
            "granted_scopes": [],
            "last_synced_at": None,
        }

    def disconnect(self) -> dict:
        return {"service": "travel", "disconnected": False,
                "message": "The travel planner uses a server API key; nothing per-user to disconnect."}

    def _tzinfo(self, params: dict):
        name = params.get("timezone") or current_app.config.get("DEFAULT_TIMEZONE") or "UTC"
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError, KeyError):
            return timezone.utc

    # --- read ---
    def read_plan_trip(self, params: dict) -> dict:
        self._api_key()
        return travel_planner.plan_travel(
            self.user, params, now=datetime.now(timezone.utc), tzinfo=self._tzinfo(params)
        )
