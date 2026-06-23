"""Google Meet connector.

Meet links are created through Google Calendar event conferenceData, so this
connector reuses the Calendar scope. It never reuses meeting credentials between
users -- each call creates a brand-new conference under the signed-in user's
account.
"""
from __future__ import annotations

import uuid

from app.integrations.core.base_connector import WRITE, GoogleConnector
from app.integrations.core.permission_policy import IntegrationError


class MeetConnector(GoogleConnector):
    key = "meet"
    label = "Google Meet"
    service_key = "meet"
    google_api = "calendar"
    google_api_version = "v3"

    CAPABILITIES = [
        {"name": "create_meeting", "mode": WRITE,
         "description": "Create a calendar event with a Google Meet link. Requires approval.",
         "params": {"title": "string", "start": "ISO8601", "end": "ISO8601", "timezone": "IANA",
                    "attendees": "[email]", "description": "string"}},
    ]

    def preview_create_meeting(self, params: dict) -> dict:
        if not (params.get("start") and params.get("end")):
            raise IntegrationError("'start' and 'end' are required.")
        return {
            "summary": "Create a Google Meet meeting (calendar event + Meet link)",
            "title": params.get("title", "Meeting"),
            "start": params.get("start"),
            "end": params.get("end"),
            "attendees": params.get("attendees", []),
            "note": "A new Meet link will be generated. Invitations will be sent to attendees.",
        }

    def execute_create_meeting(self, params: dict) -> dict:
        tz = params.get("timezone")
        body = {
            "summary": params.get("title", "Meeting"),
            "description": params.get("description"),
            "start": {"dateTime": params["start"], **({"timeZone": tz} if tz else {})},
            "end": {"dateTime": params["end"], **({"timeZone": tz} if tz else {})},
            "conferenceData": {
                "createRequest": {
                    "requestId": str(uuid.uuid4()),
                    "conferenceSolutionKey": {"type": "hangoutsMeet"},
                }
            },
        }
        if params.get("attendees"):
            body["attendees"] = [{"email": e} for e in params["attendees"]]

        event = self._service().events().insert(
            calendarId="primary", body=body, conferenceDataVersion=1, sendUpdates="all",
        ).execute()

        return {
            "status": "created",
            "event_id": event.get("id"),
            "meeting_url": event.get("hangoutLink"),
            "html_link": event.get("htmlLink"),
            "start": event.get("start"),
            "end": event.get("end"),
            "attendees": [a.get("email") for a in event.get("attendees", [])],
        }
