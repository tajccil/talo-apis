"""Google Calendar connector. Reads are safe; create/update/cancel are writes
requiring preview + approval. Can also attach a Google Meet link on create.
"""
from __future__ import annotations

import uuid

from app.integrations.core.base_connector import READ, WRITE, GoogleConnector
from app.integrations.core.permission_policy import IntegrationError


class CalendarConnector(GoogleConnector):
    key = "calendar"
    label = "Google Calendar"
    service_key = "calendar"
    google_api = "calendar"
    google_api_version = "v3"

    CAPABILITIES = [
        {"name": "list_calendars", "mode": READ, "description": "List the user's calendars.", "params": {}},
        {"name": "list_events", "mode": READ,
         "description": "List events in a time window.",
         "params": {"calendar_id": "string=primary", "time_min": "ISO8601", "time_max": "ISO8601",
                    "query": "string", "max_results": "int <= 50"}},
        {"name": "find_free_time", "mode": READ,
         "description": "Free/busy lookup across calendars.",
         "params": {"time_min": "ISO8601", "time_max": "ISO8601", "calendar_ids": "[string]"}},
        {"name": "create_event", "mode": WRITE,
         "description": "Create a calendar event (optionally with a Meet link). Requires approval.",
         "params": {"title": "string", "start": "ISO8601", "end": "ISO8601", "all_day_date": "YYYY-MM-DD",
                    "timezone": "IANA", "location": "string", "description": "string",
                    "attendees": "[email]", "add_meet": "bool", "calendar_id": "string=primary",
                    "reminder_minutes": "int minutes before start to notify"}},
        {"name": "update_event", "mode": WRITE,
         "description": "Update an existing event. Requires approval.",
         "params": {"event_id": "string", "calendar_id": "string=primary", "title": "string",
                    "start": "ISO8601", "end": "ISO8601", "location": "string", "description": "string"}},
        {"name": "cancel_event", "mode": WRITE,
         "description": "Cancel/delete an event. Requires approval.",
         "params": {"event_id": "string", "calendar_id": "string=primary"}},
    ]

    def _build_event_body(self, params: dict) -> dict:
        body: dict = {}
        if params.get("title") is not None:
            body["summary"] = params["title"]
        if params.get("location") is not None:
            body["location"] = params["location"]
        if params.get("description") is not None:
            body["description"] = params["description"]
        tz = params.get("timezone")
        if params.get("all_day_date"):
            body["start"] = {"date": params["all_day_date"]}
            body["end"] = {"date": params.get("end_date", params["all_day_date"])}
        else:
            if params.get("start"):
                body["start"] = {"dateTime": params["start"], **({"timeZone": tz} if tz else {})}
            if params.get("end"):
                body["end"] = {"dateTime": params["end"], **({"timeZone": tz} if tz else {})}
        if params.get("attendees"):
            body["attendees"] = [{"email": e} for e in params["attendees"]]
        if params.get("reminder_minutes") is not None:
            # 0 means "notify at the start", which the calendar's default
            # reminders (typically 10 minutes before) would otherwise override.
            body["reminders"] = {
                "useDefault": False,
                "overrides": [{"method": "popup", "minutes": int(params["reminder_minutes"])}],
            }
        return body

    # --- reads ---
    def read_list_calendars(self, params: dict) -> dict:
        resp = self._service().calendarList().list().execute()
        cals = [{"id": c["id"], "summary": c.get("summary"), "primary": c.get("primary", False)}
                for c in resp.get("items", [])]
        return {"calendars": cals, "count": len(cals)}

    def read_list_events(self, params: dict) -> dict:
        svc = self._service()
        resp = svc.events().list(
            calendarId=params.get("calendar_id", "primary"),
            timeMin=params.get("time_min"),
            timeMax=params.get("time_max"),
            q=params.get("query"),
            maxResults=min(int(params.get("max_results", 20) or 20), 50),
            singleEvents=True,
            orderBy="startTime",
        ).execute()
        events = [{
            "id": e.get("id"),
            "summary": e.get("summary"),
            "start": e.get("start"),
            "end": e.get("end"),
            "location": e.get("location"),
            "hangout_link": e.get("hangoutLink"),
        } for e in resp.get("items", [])]
        return {"events": events, "count": len(events)}

    def read_find_free_time(self, params: dict) -> dict:
        time_min = params.get("time_min")
        time_max = params.get("time_max")
        if not (time_min and time_max):
            raise IntegrationError("'time_min' and 'time_max' are required.")
        ids = params.get("calendar_ids") or ["primary"]
        resp = self._service().freebusy().query(body={
            "timeMin": time_min, "timeMax": time_max, "items": [{"id": i} for i in ids],
        }).execute()
        busy = {cid: cal.get("busy", []) for cid, cal in resp.get("calendars", {}).items()}
        return {"time_min": time_min, "time_max": time_max, "busy": busy}

    # --- write previews ---
    def preview_create_event(self, params: dict) -> dict:
        preview = {"summary": "Create calendar event", **self._build_event_body(params),
                   "calendar_id": params.get("calendar_id", "primary")}
        if params.get("add_meet"):
            preview["google_meet"] = "A Google Meet link will be added."
        return preview

    def preview_update_event(self, params: dict) -> dict:
        if not params.get("event_id"):
            raise IntegrationError("'event_id' is required.")
        return {"summary": "Update calendar event", "event_id": params["event_id"],
                "changes": self._build_event_body(params)}

    def preview_cancel_event(self, params: dict) -> dict:
        if not params.get("event_id"):
            raise IntegrationError("'event_id' is required.")
        return {"summary": "Cancel calendar event", "event_id": params["event_id"],
                "warning": "Approving will delete the event and notify attendees."}

    # --- write executes ---
    def execute_create_event(self, params: dict) -> dict:
        body = self._build_event_body(params)
        conf_version = 0
        if params.get("add_meet"):
            body["conferenceData"] = {
                "createRequest": {
                    "requestId": str(uuid.uuid4()),
                    "conferenceSolutionKey": {"type": "hangoutsMeet"},
                }
            }
            conf_version = 1
        event = self._service().events().insert(
            calendarId=params.get("calendar_id", "primary"),
            body=body,
            conferenceDataVersion=conf_version,
            sendUpdates="none",
        ).execute()
        return {
            "status": "created",
            "event_id": event.get("id"),
            "title": event.get("summary") or params.get("title"),
            "html_link": event.get("htmlLink"),
            "hangout_link": event.get("hangoutLink"),
            "start": params.get("start"),
            "end": params.get("end"),
        }

    def execute_update_event(self, params: dict) -> dict:
        event = self._service().events().patch(
            calendarId=params.get("calendar_id", "primary"),
            eventId=params["event_id"],
            body=self._build_event_body(params),
            sendUpdates="none",
        ).execute()
        return {
            "status": "updated",
            "event_id": event.get("id"),
            "title": event.get("summary") or params.get("title"),
            "html_link": event.get("htmlLink"),
            "start": params.get("start"),
            "end": params.get("end"),
        }

    def execute_cancel_event(self, params: dict) -> dict:
        self._service().events().delete(
            calendarId=params.get("calendar_id", "primary"),
            eventId=params["event_id"],
            sendUpdates="all",
        ).execute()
        return {
            "status": "cancelled",
            "event_id": params["event_id"],
            "title": params.get("title"),
        }
