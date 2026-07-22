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

import re
from datetime import datetime, timedelta, timezone

from app.integrations.core import permission_policy as pp
from app.integrations.core.base_connector import READ, WRITE, BaseConnector
from app.integrations.core.permission_policy import IntegrationError
from app.integrations.microsoft import calendar_connector as graph
from app.integrations.microsoft.graph_client import GraphClient

MICROSOFT = "microsoft"


def _parse_outlook_dt(value) -> datetime | None:
    raw = value
    if isinstance(value, dict):
        raw = value.get("dateTime") or value.get("date")
    if not raw:
        return None
    try:
        # Graph may return "2026-07-22T14:00:00.0000000" — trim to fromisoformat.
        text = str(raw).replace("Z", "+00:00")
        if "." in text:
            text = text.split(".", 1)[0]
        return datetime.fromisoformat(text).replace(tzinfo=None)
    except (ValueError, TypeError):
        return None


def _apply_partial_times_outlook(params: dict, event: dict) -> dict:
    """Merge clock-only / duration-only update fields onto the live event's date."""
    out = dict(params or {})
    base = _parse_outlook_dt(event.get("start"))
    if base is None:
        return out
    if out.get("start_time") and not out.get("start"):
        try:
            h, m = (int(x) for x in str(out["start_time"]).split(":")[:2])
            out["start"] = datetime(base.year, base.month, base.day, h, m).isoformat()
        except (ValueError, TypeError):
            pass
    if out.get("end_time") and not out.get("end"):
        try:
            h, m = (int(x) for x in str(out["end_time"]).split(":")[:2])
            end_dt = datetime(base.year, base.month, base.day, h, m)
            start_dt = _parse_outlook_dt({"dateTime": out["start"]}) if out.get("start") else base
            if start_dt and end_dt <= start_dt:
                end_dt = end_dt + timedelta(days=1)
            out["end"] = end_dt.isoformat()
        except (ValueError, TypeError):
            pass
    if out.get("duration_minutes") and not out.get("end"):
        start_dt = _parse_outlook_dt({"dateTime": out["start"]}) if out.get("start") else base
        if start_dt:
            out["start"] = out.get("start") or start_dt.isoformat()
            out["end"] = (start_dt + timedelta(minutes=int(out["duration_minutes"]))).isoformat()
    for k in ("start_time", "end_time", "duration_minutes"):
        out.pop(k, None)
    return out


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


# Whole-string address check for the attendee backstop (mirrors the Google
# calendar connector). Names are resolved to addresses upstream
# (attendee_resolution); this only fires if one slips through.
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _require_email_attendees(attendees) -> None:
    invalid = [e for e in (attendees or []) if not _EMAIL_RE.match((e or "").strip())]
    if invalid:
        raise IntegrationError(
            "attendee is not an email address: " + ", ".join(map(str, invalid))
        )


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
    if params.get("all_day_date"):
        # Graph has no bare-date field like Google's {"date": ...} -- an
        # all-day event is a normal dateTime range flagged isAllDay, with the
        # end exclusive (start date + 1 day), per Graph's documented convention.
        date_str = params["all_day_date"]
        end_date_str = params.get("end_date") or date_str
        y, mo, d = (int(x) for x in end_date_str.split("-"))
        end_date_str = (datetime(y, mo, d) + timedelta(days=1)).strftime("%Y-%m-%d")
        body["start"] = {"dateTime": f"{date_str}T00:00:00", "timeZone": tz}
        body["end"] = {"dateTime": f"{end_date_str}T00:00:00", "timeZone": tz}
        body["isAllDay"] = True
    else:
        if params.get("start"):
            body["start"] = {"dateTime": params["start"], "timeZone": tz}
        if params.get("end"):
            body["end"] = {"dateTime": params["end"], "timeZone": tz}
    if params.get("_attendees_objs") is not None:
        # Pre-merged roster (attendee ADD on an update) — full Graph objects so a
        # PATCH doesn't wipe the guests already on the event.
        body["attendees"] = params["_attendees_objs"]
    elif params.get("attendees"):
        _require_email_attendees(params["attendees"])
        body["attendees"] = [
            {"emailAddress": {"address": e}, "type": "required"} for e in params["attendees"]
        ]
    if params.get("recurrence"):
        recurrence = _build_recurrence(params["recurrence"], params.get("start"))
        if recurrence:
            body["recurrence"] = recurrence
    if params.get("reminder_minutes") is not None:
        minutes = int(params["reminder_minutes"])
        body["isReminderOn"] = minutes > 0
        if minutes > 0:
            body["reminderMinutesBeforeStart"] = minutes
    if online_meeting:
        body["isOnlineMeeting"] = True
        body["onlineMeetingProvider"] = "teamsForBusiness"
    return body


_RECURRENCE_PATTERN_TYPES = {
    "daily": "daily",
    "weekly": "weekly",
    "monthly": "absoluteMonthly",
    "yearly": "absoluteYearly",
}


def _weekday_name(start_iso: str) -> str | None:
    try:
        return datetime.fromisoformat(start_iso).strftime("%A").lower()
    except (TypeError, ValueError):
        return None


def _build_recurrence(rec: dict, start_iso: str | None) -> dict | None:
    """Map the provider-agnostic compiled recurrence shape to Graph's
    ``recurrence.pattern``/``recurrence.range`` event property.

    An UPDATE may pass a partial change with no frequency ("make it Tuesday").
    We can't read the existing Graph rule here, so we default a weekday change to
    a weekly series and otherwise skip recurrence (returning ``None``) rather than
    reject the whole update — the create path always supplies a frequency.
    """
    freq = rec.get("freq")
    if not freq:
        if rec.get("days_of_week"):
            rec = {**rec, "freq": "weekly"}
            freq = "weekly"
        else:
            return None
    pattern_type = _RECURRENCE_PATTERN_TYPES.get(freq)
    if not pattern_type:
        raise IntegrationError(f"Unsupported recurrence frequency '{freq}'.")

    pattern: dict = {"type": pattern_type, "interval": int(rec.get("interval") or 1)}
    if pattern_type == "weekly":
        days = rec.get("days_of_week") or ([_weekday_name(start_iso)] if start_iso else [])
        days = [d for d in days if d]
        if not days:
            raise IntegrationError("A weekly recurrence needs at least one day of the week.")
        pattern["daysOfWeek"] = days
    if pattern_type in ("absoluteMonthly", "absoluteYearly"):
        day_of_month = rec.get("day_of_month")
        if not day_of_month and start_iso:
            day_of_month = int(start_iso[8:10])
        if not day_of_month:
            raise IntegrationError("A monthly/yearly recurrence needs a day of the month.")
        pattern["dayOfMonth"] = int(day_of_month)
        if pattern_type == "absoluteYearly":
            pattern["month"] = int(start_iso[5:7]) if start_iso else 1

    if not start_iso:
        raise IntegrationError("A recurring event needs a start date.")
    range_start = start_iso[:10]
    end = rec.get("end") or {"type": "never"}
    if end.get("type") == "after":
        range_ = {"type": "numbered", "startDate": range_start, "numberOfOccurrences": int(end["count"])}
    elif end.get("type") == "on_date":
        range_ = {"type": "endDate", "startDate": range_start, "endDate": end["date"]}
    else:
        range_ = {"type": "noEnd", "startDate": range_start}
    return {"pattern": pattern, "range": range_}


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
         "params": {"title": "string", "start": "ISO8601", "end": "ISO8601", "all_day_date": "YYYY-MM-DD",
                    "timezone": "IANA, per-event", "location": "string", "description": "string",
                    "attendees": "[email]", "recurrence": "dict (freq/interval/days_of_week/day_of_month/end)",
                    "reminder_minutes": "int (0 = off)"}},
        {"name": "create_meeting", "mode": WRITE,
         "description": "Create an Outlook event with a Microsoft Teams online meeting. Requires approval.",
         "params": {"title": "string", "start": "ISO8601", "end": "ISO8601", "all_day_date": "YYYY-MM-DD",
                    "timezone": "IANA, per-event", "location": "string", "description": "string",
                    "attendees": "[email]", "recurrence": "dict (freq/interval/days_of_week/day_of_month/end)",
                    "reminder_minutes": "int (0 = off)"}},
        {"name": "update_event", "mode": WRITE,
         "description": "Update an existing Outlook event (whole series, if recurring). Requires approval.",
         "params": {"event_id": "string", "title": "string", "start": "ISO8601",
                    "end": "ISO8601", "timezone": "IANA, per-event", "location": "string",
                    "description": "string", "recurrence": "dict", "reminder_minutes": "int (0 = off)"}},
        {"name": "cancel_event", "mode": WRITE,
         "description": "Cancel/delete an Outlook event (whole series, if recurring). Requires approval.",
         "params": {"event_id": "string"}},
        {"name": "get_schedule", "mode": READ,
         "description": "Free/busy lookup for the signed-in organizer (or given schedules).",
         "params": {"start": "ISO8601", "end": "ISO8601", "timezone": "IANA", "schedules": "[email] (optional)"}},
        {"name": "get_event", "mode": READ,
         "description": "Fetch one Outlook event by id, including its live attendee list and "
                        "each attendee's RSVP status (used to verify an invite went out).",
         "params": {"event_id": "string"}},
    ]

    # Background knowledge sync. Uses /me/events/delta (series-master grain: one
    # KnowledgeItem per event/series, the right unit for recall) rather than
    # calendarView/delta, which expands a recurring series into one row per
    # occurrence (volume explosion). Free/busy scheduling still uses the live
    # list_events/get_schedule tools above.
    SYNC_SOURCES = [
        {
            "resource": "events",
            "item_type": "event",
            "cursor_type": "delta",
            "initial_path": "/me/events/delta",
            "select": [
                "id", "subject", "bodyPreview", "start", "end", "location",
                "attendees", "organizer", "recurrence", "isAllDay", "type",
            ],
            "normalize": "sync_normalize_event",
            "requires_scope": ["Calendars.Read"],
        },
    ]

    def sync_normalize_event(self, raw: dict) -> dict | None:
        from app.integrations.microsoft import sync_normalizers
        return sync_normalizers.normalize_event(raw)

    # --- reads ---
    def read_list_events(self, params: dict) -> dict:
        account = pp.require_connected_service(self.user, self.service_key)
        # Accept both the native start/end and the Google list schema's
        # time_min/time_max, since the list intent's twin reuses that schema.
        start = params.get("start") or params.get("time_min")
        end = params.get("end") or params.get("time_max")
        # Graph's /me/calendarView REQUIRES a start/end window — a call with
        # neither (e.g. a bare "what's on my calendar") would otherwise send
        # startDateTime=None and get a 400. Default to now .. now+7 days, matching
        # the CAPABILITIES contract above ("default: now" / "now + 7 days").
        if not start or not end:
            now = datetime.now(timezone.utc)
            start = start or now.isoformat()
            end = end or (now + timedelta(days=7)).isoformat()
        events = graph.list_events(account, start, end)
        return {"events": events, "count": len(events)}

    def read_get_event(self, params: dict) -> dict:
        """One Outlook event by id, with its live attendees + RSVP status.
        Normalizes to the same ``{"email","response_status"}`` attendee shape as
        Google's get_event so status_verification is provider-agnostic."""
        event_id = params.get("event_id")
        if not event_id:
            raise IntegrationError("'event_id' is required.")
        data = self._graph().get(
            f"/me/events/{event_id}",
            params={"$select": "id,subject,start,end,location,attendees,isCancelled"},
        )
        return {
            "id": data.get("id"),
            "summary": data.get("subject"),
            "start": (data.get("start") or {}).get("dateTime"),
            "end": (data.get("end") or {}).get("dateTime"),
            "location": (data.get("location") or {}).get("displayName"),
            "status": "cancelled" if data.get("isCancelled") else "confirmed",
            "attendees": [
                {"email": ((a.get("emailAddress") or {}).get("address") or "").lower(),
                 "response_status": (a.get("status") or {}).get("response")}
                for a in (data.get("attendees") or [])
            ],
        }

    def read_get_schedule(self, params: dict) -> dict:
        start = params.get("start") or params.get("time_min")
        end = params.get("end") or params.get("time_max")
        if not (start and end):
            raise IntegrationError("'start' and 'end' are required.")
        schedules = params.get("schedules") or [self._organizer_email()]
        tz = params.get("timezone") or "UTC"
        body = {
            "schedules": schedules,
            "startTime": {"dateTime": start, "timeZone": tz},
            "endTime": {"dateTime": end, "timeZone": tz},
            "availabilityViewInterval": 30,
        }
        resp = self._graph().post("/me/calendar/getSchedule", json=body)
        busy: dict = {}
        for sched in resp.get("value", []):
            items = sched.get("scheduleItems") or []
            busy[sched.get("scheduleId")] = [
                {"start": it.get("start", {}).get("dateTime"), "end": it.get("end", {}).get("dateTime"),
                 "status": it.get("status")}
                for it in items if it.get("status") in ("busy", "tentative", "oof")
            ]
        return {"time_min": start, "time_max": end, "busy": busy}

    def _organizer_email(self) -> str:
        profile = self._graph().get("/me", params={"$select": "mail,userPrincipalName"})
        email = profile.get("mail") or profile.get("userPrincipalName")
        if not email:
            raise IntegrationError("Could not resolve your Microsoft account email for a free/busy check.")
        return email

    def _conflict_warnings(self, params: dict) -> list[dict]:
        """Non-blocking: a failed free/busy lookup must never stop scheduling."""
        start, end = params.get("start"), params.get("end")
        if not (start and end):
            return []
        try:
            schedule = self.read_get_schedule({"start": start, "end": end, "timezone": params.get("timezone")})
        except Exception:  # noqa: BLE001 - best-effort; a broken conflict check must never block scheduling
            return []
        conflicts = []
        for busy_list in schedule.get("busy", {}).values():
            for busy in busy_list:
                b_start, b_end = busy.get("start"), busy.get("end")
                if b_start and b_end and b_start < end and start < b_end:
                    conflicts.append(busy)
        return conflicts

    # --- write previews ---
    def preview_create_event(self, params: dict) -> dict:
        return {"summary": "Create an Outlook calendar event",
                "conflicts": self._conflict_warnings(params), **_summary_fields(params)}

    def preview_create_meeting(self, params: dict) -> dict:
        return {"summary": "Create an Outlook event with a Teams meeting",
                "online_meeting": "A Microsoft Teams join link will be added.",
                "conflicts": self._conflict_warnings(params), **_summary_fields(params)}

    def preview_update_event(self, params: dict) -> dict:
        if not params.get("event_id"):
            raise IntegrationError("'event_id' is required.")
        return {"summary": "Update an Outlook calendar event", "event_id": params["event_id"],
                "conflicts": self._conflict_warnings(params), **_summary_fields(params)}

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
        raw = dict(params)
        time_requested = any(
            raw.get(k) not in (None, "", [], {})
            for k in ("start", "end", "start_time", "end_time", "duration_minutes")
        )
        # Merge clock-only / duration-only fields onto the live event's date
        # (same fix as Google — otherwise a time follow-up PATCHes nothing).
        if any(raw.get(k) for k in ("start_time", "end_time", "duration_minutes")):
            try:
                live = self._graph().get(
                    f"/me/events/{params['event_id']}",
                    params={"$select": "start,end"},
                )
                params = _apply_partial_times_outlook(params, live)
            except Exception:  # noqa: BLE001 — fall through; guard below catches it
                pass
        params = self._merge_added_attendees(params)
        body = _build_event_body(params)
        if not body:
            raise IntegrationError("Nothing to update.")
        if time_requested and not (body.get("start") or body.get("end")):
            raise IntegrationError(
                "Couldn't apply the requested time change to this calendar event."
            )
        event = self._graph().patch(f"/me/events/{params['event_id']}", json=body)
        start = (event.get("start") or {}).get("dateTime") or params.get("start")
        end = (event.get("end") or {}).get("dateTime") or params.get("end")
        return {
            "status": "updated",
            "event_id": event.get("id") or params["event_id"],
            "title": event.get("subject") or params.get("title"),
            "html_link": event.get("webLink"),
            "start": start,
            "end": end,
            "recurrence": params.get("recurrence"),
            "attendees": [
                (a.get("emailAddress") or {}).get("address")
                for a in (event.get("attendees") or [])
                if (a.get("emailAddress") or {}).get("address")
            ] or params.get("attendees"),
            "_audit": {"status": "updated", "event_id": params["event_id"]},
        }

    def _merge_added_attendees(self, params: dict) -> dict:
        """Attendee ADD/REMOVE on an update: merge the delta onto the event's
        CURRENT Graph attendee collection (a PATCH otherwise REPLACES it, dropping
        everyone already invited). A failed read drops the attendee change rather
        than risk wiping the roster — never replace on failure."""
        mode = params.get("attendees_mode")
        if mode not in ("add", "remove") or not params.get("attendees"):
            return params
        _require_email_attendees(params["attendees"])  # backstop; resolved upstream
        try:
            current = self._graph().get(
                f"/me/events/{params['event_id']}", params={"$select": "attendees"},
            )
            existing = current.get("attendees") or []
        except Exception:  # noqa: BLE001 - best-effort; never block or roster-wipe
            return {k: v for k, v in params.items() if k not in ("attendees", "attendees_mode")}
        if mode == "remove":
            drop = {(e or "").strip().lower() for e in params.get("attendees") or []}
            kept = [a for a in existing
                    if ((a.get("emailAddress") or {}).get("address") or "").lower() not in drop]
            return {**params, "_attendees_objs": kept}
        seen = {((a.get("emailAddress") or {}).get("address") or "").lower() for a in existing}
        merged = list(existing)
        for e in params.get("attendees") or []:
            if e and e.lower() not in seen:
                merged.append({"emailAddress": {"address": e}, "type": "required"})
                seen.add(e.lower())
        return {**params, "_attendees_objs": merged}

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
        "recurrence": params.get("recurrence"),
        "reminder_minutes": params.get("reminder_minutes"),
    }
