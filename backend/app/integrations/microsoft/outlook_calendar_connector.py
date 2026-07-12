"""Outlook Calendar as a first-class connector.

Wraps Microsoft Graph in the same ``BaseConnector`` contract the Google services
use, so the dashboard, the connections API, and the automation tool registry
treat Outlook exactly like Google Calendar -- no provider special-casing above
this layer.

Reads (``list_events``) are safe; ``create_event`` / ``create_meeting`` /
``update_event`` / ``cancel_event`` are writes that require preview + approval,
mirroring ``google.calendar_connector``. ``create_meeting`` adds a Microsoft
Teams online meeting -- the Graph equivalent of a Google Meet link.
"""
from __future__ import annotations

from app.integrations.core import permission_policy as pp
from app.integrations.core.base_connector import READ, WRITE, BaseConnector
from app.integrations.core.permission_policy import IntegrationError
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


def _build_event_body(params: dict, *, online_meeting: bool = False) -> dict:
    """Translate the calendar schema's compiled params into a Graph event body.

    ``start``/``end`` arrive as naive ISO 8601 strings plus an IANA ``timezone``
    (defaulted from ``DEFAULT_TIMEZONE`` at compile time); Graph needs the zone on
    each end. ``attendees`` is a list of plain email addresses.
    """
    tz = params.get("timezone") or "UTC"
    body: dict = {}
    if params.get("title") is not None:
        body["subject"] = params["title"]
    if params.get("description") is not None:
        body["body"] = {"contentType": "text", "content": params["description"]}
    if params.get("location") is not None:
        body["location"] = {"displayName": params["location"]}
    if params.get("start"):
        body["start"] = {"dateTime": params["start"], "timeZone": tz}
    if params.get("end"):
        body["end"] = {"dateTime": params["end"], "timeZone": tz}
    if params.get("attendees"):
        body["attendees"] = [
            {"emailAddress": {"address": e}, "type": "required"} for e in params["attendees"]
        ]
    if online_meeting:
        body["isOnlineMeeting"] = True
        body["onlineMeetingProvider"] = "teamsForBusiness"
    return body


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
        {"name": "create_event", "mode": WRITE,
         "description": "Create an Outlook calendar event. Requires approval.",
         "params": {"title": "string", "start": "ISO8601", "end": "ISO8601",
                    "timezone": "IANA", "location": "string", "description": "string",
                    "attendees": "[email]"}},
        {"name": "create_meeting", "mode": WRITE,
         "description": "Create an Outlook event with a Microsoft Teams online meeting. Requires approval.",
         "params": {"title": "string", "start": "ISO8601", "end": "ISO8601",
                    "timezone": "IANA", "location": "string", "description": "string",
                    "attendees": "[email]"}},
        {"name": "update_event", "mode": WRITE,
         "description": "Update an existing Outlook event. Requires approval.",
         "params": {"event_id": "string", "title": "string", "start": "ISO8601",
                    "end": "ISO8601", "timezone": "IANA", "location": "string",
                    "description": "string"}},
        {"name": "cancel_event", "mode": WRITE,
         "description": "Cancel/delete an Outlook event. Requires approval.",
         "params": {"event_id": "string"}},
    ]

    # --- reads ---
    def read_list_events(self, params: dict) -> dict:
        account = pp.require_connected_service(self.user, self.service_key)
        # Accept both the native start/end and the Google list schema's
        # time_min/time_max, since the list intent's twin reuses that schema.
        start = params.get("start") or params.get("time_min")
        end = params.get("end") or params.get("time_max")
        events = graph.list_events(account, start, end)
        return {"events": events, "count": len(events)}

    # --- write previews ---
    def preview_create_event(self, params: dict) -> dict:
        return {"summary": "Create an Outlook calendar event", **_summary_fields(params)}

    def preview_create_meeting(self, params: dict) -> dict:
        return {"summary": "Create an Outlook event with a Teams meeting",
                "online_meeting": "A Microsoft Teams join link will be added.",
                **_summary_fields(params)}

    def preview_update_event(self, params: dict) -> dict:
        if not params.get("event_id"):
            raise IntegrationError("'event_id' is required.")
        return {"summary": "Update an Outlook calendar event", "event_id": params["event_id"],
                **_summary_fields(params)}

    def preview_cancel_event(self, params: dict) -> dict:
        if not params.get("event_id"):
            raise IntegrationError("'event_id' is required.")
        return {"summary": "Cancel an Outlook calendar event", "event_id": params["event_id"],
                "warning": "Approving will delete the event and notify attendees."}

    # --- write executes ---
    def execute_create_event(self, params: dict) -> dict:
        return self._create(params, online_meeting=False)

    def execute_create_meeting(self, params: dict) -> dict:
        return self._create(params, online_meeting=True)

    def _create(self, params: dict, *, online_meeting: bool) -> dict:
        body = _build_event_body(params, online_meeting=online_meeting)
        if not body.get("start") or not body.get("end"):
            raise IntegrationError("An event needs a start and end time.")
        event = self._graph().post("/me/events", json=body)
        result = {
            "status": "created",
            "event_id": event.get("id"),
            "title": event.get("subject") or params.get("title"),
            "html_link": event.get("webLink"),
            "start": params.get("start"),
            "end": params.get("end"),
        }
        join_url = (event.get("onlineMeeting") or {}).get("joinUrl")
        if online_meeting:
            result["teams_join_url"] = join_url
        result["_audit"] = {"status": "created", "event_id": result["event_id"]}
        return result

    def execute_update_event(self, params: dict) -> dict:
        if not params.get("event_id"):
            raise IntegrationError("'event_id' is required.")
        body = _build_event_body(params)
        if not body:
            raise IntegrationError("Nothing to update.")
        event = self._graph().patch(f"/me/events/{params['event_id']}", json=body)
        return {
            "status": "updated",
            "event_id": event.get("id") or params["event_id"],
            "title": event.get("subject") or params.get("title"),
            "html_link": event.get("webLink"),
            "start": params.get("start"),
            "end": params.get("end"),
            "_audit": {"status": "updated", "event_id": params["event_id"]},
        }

    def execute_cancel_event(self, params: dict) -> dict:
        if not params.get("event_id"):
            raise IntegrationError("'event_id' is required.")
        self._graph().delete(f"/me/events/{params['event_id']}")
        return {
            "status": "cancelled",
            "event_id": params["event_id"],
            "title": params.get("title"),
            "_audit": {"status": "cancelled", "event_id": params["event_id"]},
        }


def _summary_fields(params: dict) -> dict:
    """The human-readable fields shown in a write preview."""
    return {
        "title": params.get("title"),
        "start": params.get("start"),
        "end": params.get("end"),
        "location": params.get("location"),
        "attendees": params.get("attendees"),
    }
