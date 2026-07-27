"""Google Calendar connector. Reads are safe; create/update/cancel are writes
requiring preview + approval. Can also attach a Google Meet link on create.
"""
from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timedelta

from app.integrations.core.base_connector import READ, WRITE, GoogleConnector
from app.integrations.core.permission_policy import IntegrationError

log = logging.getLogger(__name__)

# Whole-string address check for the attendee backstop below.
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_RRULE_FREQ = {"daily": "DAILY", "weekly": "WEEKLY", "monthly": "MONTHLY", "yearly": "YEARLY"}
_RRULE_DAY = {
    "monday": "MO", "tuesday": "TU", "wednesday": "WE", "thursday": "TH",
    "friday": "FR", "saturday": "SA", "sunday": "SU",
}
_FREQ_FROM_RRULE = {v: k for k, v in _RRULE_FREQ.items()}
_DAY_FROM_RRULE = {v: k for k, v in _RRULE_DAY.items()}


def _rrule_from_recurrence(recurrence: dict) -> str | None:
    """A provider-agnostic recurrence dict (see intent_schemas._compile_recurrence)
    -> an RFC 5545 RRULE string for Google Calendar's ``event["recurrence"]``."""
    freq = _RRULE_FREQ.get((recurrence or {}).get("freq"))
    if not freq:
        return None
    parts = [f"FREQ={freq}"]
    interval = recurrence.get("interval") or 1
    if interval and int(interval) > 1:
        parts.append(f"INTERVAL={int(interval)}")
    if freq == "WEEKLY" and recurrence.get("days_of_week"):
        days = [_RRULE_DAY[d] for d in recurrence["days_of_week"] if d in _RRULE_DAY]
        if days:
            parts.append("BYDAY=" + ",".join(days))
    if freq == "MONTHLY":
        # "first Monday" -> BYDAY=1MO / "last Friday" -> BYDAY=-1FR.
        setpos = recurrence.get("setpos")
        day = (recurrence.get("days_of_week") or [None])[0]
        if setpos and day in _RRULE_DAY:
            parts.append(f"BYDAY={int(setpos)}{_RRULE_DAY[day]}")
        elif recurrence.get("day_of_month"):
            parts.append(f"BYMONTHDAY={int(recurrence['day_of_month'])}")
    end = recurrence.get("end") or {}
    if end.get("type") == "after" and end.get("count"):
        parts.append(f"COUNT={int(end['count'])}")
    elif end.get("type") == "on_date" and end.get("date"):
        parts.append(f"UNTIL={str(end['date']).replace('-', '')}T235959Z")
    elif end.get("type") == "until_exact" and end.get("datetime"):
        # A pre-formatted UTC UNTIL (``YYYYMMDDTHHMMSSZ``) — second-precision,
        # so truncating a *timed* series "this and following" excludes the chosen
        # instance itself (a day-granularity UNTIL would wrongly keep it).
        parts.append(f"UNTIL={end['datetime']}")
    return "RRULE:" + ";".join(parts)


def _parse_event_dt(value) -> datetime | None:
    """Google ``start``/``end`` dict or ISO string → naive local datetime."""
    raw = value
    if isinstance(value, dict):
        raw = value.get("dateTime") or value.get("date")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).replace(tzinfo=None)
    except (ValueError, TypeError):
        return None


def _combine_date_hm(base: datetime, hm: str) -> datetime | None:
    try:
        h, m = (int(x) for x in str(hm).split(":")[:2])
        return datetime(base.year, base.month, base.day, h, m)
    except (ValueError, TypeError):
        return None


def _apply_partial_times(params: dict, event: dict) -> dict:
    """Merge clock-only / duration-only update fields onto the live event's date.

    Follow-ups like "update it for 2–3 PM" or "make it 1 hour" compile
    ``start_time``/``end_time``/``duration_minutes`` without a full ISO start —
    without this merge the PATCH body has no ``start``/``end`` and Google no-ops.
    """
    out = dict(params or {})
    base = _parse_event_dt(event.get("start"))
    if base is None:
        return out
    if out.get("start_time") and not out.get("start"):
        start_dt = _combine_date_hm(base, out["start_time"])
        if start_dt:
            out["start"] = start_dt.isoformat()
    if out.get("end_time") and not out.get("end"):
        end_dt = _combine_date_hm(base, out["end_time"])
        if end_dt:
            start_dt = _parse_event_dt({"dateTime": out["start"]}) if out.get("start") else base
            if start_dt and end_dt <= start_dt:
                end_dt = end_dt + timedelta(days=1)
            out["end"] = end_dt.isoformat()
    if out.get("duration_minutes") and not out.get("end"):
        start_dt = _parse_event_dt({"dateTime": out["start"]}) if out.get("start") else base
        if start_dt:
            out["start"] = out.get("start") or start_dt.isoformat()
            out["end"] = (start_dt + timedelta(minutes=int(out["duration_minutes"]))).isoformat()
    for k in ("start_time", "end_time", "duration_minutes"):
        out.pop(k, None)
    return out


def _times_applied(wanted: str | None, got) -> bool:
    """True when Google's returned start/end matches the requested ISO (to the minute)."""
    if not wanted:
        return True
    got_dt = _parse_event_dt(got)
    want_dt = _parse_event_dt(wanted)
    if got_dt is None or want_dt is None:
        return False
    return got_dt.replace(second=0, microsecond=0) == want_dt.replace(second=0, microsecond=0)


def _first_rrule(recurrence_lines) -> str | None:
    """The RRULE line from a Google event's ``recurrence`` list, if any."""
    for line in recurrence_lines or []:
        if isinstance(line, str) and line.upper().lstrip().startswith("RRULE"):
            return line
    return None


def _recurrence_from_rrule(rrule: str | None) -> dict | None:
    """Parse an RFC 5545 RRULE string back into the provider-agnostic dict.

    The inverse of :func:`_rrule_from_recurrence`, used to merge a partial
    change ("make it Tuesday") onto an event's existing rule. Returns ``None``
    when the string carries no usable frequency.
    """
    if not rrule:
        return None
    body = rrule.split(":", 1)[1] if ":" in rrule else rrule
    parts = dict(p.split("=", 1) for p in body.split(";") if "=" in p)
    freq = _FREQ_FROM_RRULE.get(parts.get("FREQ", "").upper())
    if not freq:
        return None
    out: dict = {"freq": freq, "interval": int(parts.get("INTERVAL") or 1)}
    if parts.get("BYDAY"):
        days, setpos = [], None
        for tok in parts["BYDAY"].split(","):
            m = re.match(r"([+-]?\d+)?([A-Z]{2})", tok.strip().upper())
            if not m:
                continue
            if m.group(1):
                setpos = int(m.group(1))
            day = _DAY_FROM_RRULE.get(m.group(2))
            if day:
                days.append(day)
        if days:
            out["days_of_week"] = days
        if setpos is not None:
            out["setpos"] = setpos
    if parts.get("BYMONTHDAY"):
        try:
            out["day_of_month"] = int(parts["BYMONTHDAY"])
        except ValueError:
            pass
    if parts.get("COUNT"):
        try:
            out["end"] = {"type": "after", "count": int(parts["COUNT"])}
        except ValueError:
            pass
    elif parts.get("UNTIL"):
        m = re.match(r"(\d{4})(\d{2})(\d{2})", parts["UNTIL"])
        if m:
            out["end"] = {"type": "on_date", "date": f"{m.group(1)}-{m.group(2)}-{m.group(3)}"}
    else:
        out["end"] = {"type": "never"}
    return out


def _merge_recurrence(base: dict, change: dict) -> dict:
    """Overlay a partial recurrence ``change`` onto an event's existing ``base``.

    Carries the current frequency/interval/end forward and applies only what the
    user actually changed, so "make it Tuesday" on a weekly-Thursday series yields
    a weekly-Tuesday rule (old rule replaced, not appended).
    """
    merged = dict(base)
    if change.get("freq"):
        merged["freq"] = change["freq"]
    if change.get("interval") is not None:
        merged["interval"] = change["interval"]
    if change.get("days_of_week"):
        merged["days_of_week"] = change["days_of_week"]
        # Switching to a weekday-based rule drops a stale day-of-month.
        if change.get("setpos") is None:
            merged.pop("day_of_month", None)
    if change.get("setpos") is not None:
        merged["setpos"] = change["setpos"]
    elif change.get("days_of_week"):
        merged.pop("setpos", None)
    if change.get("day_of_month") is not None:
        merged["day_of_month"] = change["day_of_month"]
        merged.pop("days_of_week", None)
        merged.pop("setpos", None)
    if change.get("end") is not None:
        merged["end"] = change["end"]
    return merged


def _ensure_rfc3339(value) -> str:
    """Google freebusy requires an offset or Z; naive ISO becomes UTC."""
    from datetime import timezone
    text = str(value or "").strip()
    if not text:
        return text
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return text
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _event_start_dt(event: dict | None):
    """A Google event's start as an aware ``datetime`` (``dateTime`` or all-day
    ``date``), or ``None``. Kept tolerant — a parse failure is treated as "no
    start", never an exception, so a scoped cancel degrades to a plain delete."""
    from datetime import datetime, timezone
    node = (event or {}).get("start") or {}
    raw = node.get("dateTime") or node.get("date") if isinstance(node, dict) else None
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _plan_cancel(scope: str, *, event_id: str, recurring_event_id: str | None,
                 instance_start, master_recurrence, master_start) -> dict:
    """Pure decision for a scoped recurring cancel — no network, fully testable.

    Returns one of:
      * ``{"op": "delete", "event_id": <id>}`` — delete that id outright.
      * ``{"op": "truncate", "master_id": <id>, "recurrence": [<RRULE>]}`` —
        patch the master so the series ends before ``instance_start``.

    ``scope`` is "instance" | "following" | "series". Anything not a recurring
    instance (no ``recurring_event_id``) or that can't be truncated safely
    degrades to a straightforward delete.
    """
    from datetime import timedelta, timezone

    if scope == "series":
        return {"op": "delete", "event_id": recurring_event_id or event_id}

    if scope != "following":  # "instance" / unknown -> just this occurrence
        return {"op": "delete", "event_id": event_id}

    # --- "this and following" -------------------------------------------------
    if not recurring_event_id:
        return {"op": "delete", "event_id": event_id}  # not an instance of a series
    if instance_start is None:
        return {"op": "delete", "event_id": recurring_event_id}  # can't place UNTIL -> whole series

    until_dt = instance_start.astimezone(timezone.utc) - timedelta(seconds=1)
    # First-instance guard: an UNTIL at//before the series start would leave an
    # empty rule — that's just "delete the whole series".
    if master_start is not None and until_dt <= master_start.astimezone(timezone.utc):
        return {"op": "delete", "event_id": recurring_event_id}

    base = _recurrence_from_rrule(_first_rrule(master_recurrence))
    if not base:
        return {"op": "delete", "event_id": recurring_event_id}  # no usable rule -> whole series
    base = {**base, "end": {"type": "until_exact", "datetime": until_dt.strftime("%Y%m%dT%H%M%SZ")}}
    rrule = _rrule_from_recurrence(base)
    if not rrule:
        return {"op": "delete", "event_id": recurring_event_id}
    return {"op": "truncate", "master_id": recurring_event_id, "recurrence": [rrule]}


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
        {"name": "get_event", "mode": READ,
         "description": "Fetch one event by id, including its live attendee list and "
                        "each attendee's RSVP status (used to verify an invite went out).",
         "params": {"event_id": "string", "calendar_id": "string=primary"}},
        {"name": "create_event", "mode": WRITE,
         "description": "Create a calendar event (optionally with a Meet link). Requires approval.",
         "params": {"title": "string", "start": "ISO8601", "end": "ISO8601", "all_day_date": "YYYY-MM-DD",
                    "timezone": "IANA", "location": "string", "description": "string",
                    "attendees": "[email]", "add_meet": "bool", "calendar_id": "string=primary",
                    "recurrence": "object", "reminder_minutes": "int minutes before start to notify"}},
        {"name": "update_event", "mode": WRITE,
         "description": "Update an existing event. Requires approval.",
         "params": {"event_id": "string", "calendar_id": "string=primary", "title": "string",
                    "start": "ISO8601", "end": "ISO8601", "location": "string", "description": "string",
                    "recurrence": "object", "reminder_minutes": "int"}},
        {"name": "cancel_event", "mode": WRITE,
         "description": "Cancel/delete an event. Requires approval.",
         "params": {"event_id": "string", "calendar_id": "string=primary"}},
    ]

    # Background knowledge sync (custom snapshot fetch). singleEvents=False keeps
    # the series-master grain — one KnowledgeItem per event/series, not one per
    # occurrence (matching the Outlook decision). Idempotent via content_hash.
    SYNC_SOURCES = [
        {
            "resource": "events",
            "item_type": "event",
            "cursor_type": "custom",
            "normalize": "sync_normalize_event",
            "requires_scope": ["calendar.events"],
        },
    ]

    def sync_normalize_event(self, raw: dict) -> dict | None:
        from app.integrations.google import sync_normalizers
        return sync_normalizers.normalize_event(raw)

    def sync_fetch_page(self, cfg: dict, cursor):
        """Return (items, next_cursor, cursor_kind, done). Recent events from the
        primary calendar at series-master grain (singleEvents=False)."""
        svc = self._service()
        resp = (
            svc.events()
            .list(calendarId="primary", maxResults=50, singleEvents=False, orderBy="updated")
            .execute()
        )
        return resp.get("items", []), None, "timestamp", True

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
        if params.get("_attendees_objs") is not None:
            # A pre-merged roster (attendee ADD on an update) — full objects so
            # each existing guest's responseStatus survives the patch.
            body["attendees"] = params["_attendees_objs"]
        elif params.get("attendees"):
            # Backstop: a bare name here (e.g. "harish") makes Google 400 with
            # "Invalid attendee email". Attendee names are meant to be resolved to
            # addresses upstream (see attendee_resolution); if one slips through,
            # fail loud rather than dropping the guest silently or 400-ing raw.
            invalid = [e for e in params["attendees"] if not _EMAIL_RE.match((e or "").strip())]
            if invalid:
                raise IntegrationError(
                    "attendee is not an email address: " + ", ".join(map(str, invalid))
                )
            body["attendees"] = [{"email": e} for e in params["attendees"]]
        if params.get("recurrence"):
            rrule = _rrule_from_recurrence(params["recurrence"])
            if rrule:
                body["recurrence"] = [rrule]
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
            "organizer": e.get("organizer"),
            "attendees": e.get("attendees"),
        } for e in resp.get("items", [])]
        return {"events": events, "count": len(events)}

    def read_get_event(self, params: dict) -> dict:
        """One event by id, with its live attendees + RSVP status. Normalizes
        attendees to ``[{"email","response_status"}]`` (matching Outlook's
        get_event) so status_verification can check invites provider-agnostically."""
        event_id = params.get("event_id")
        if not event_id:
            raise IntegrationError("'event_id' is required.")
        e = self._service().events().get(
            calendarId=params.get("calendar_id", "primary"), eventId=event_id,
        ).execute()
        return {
            "id": e.get("id"),
            "summary": e.get("summary"),
            "start": e.get("start"),
            "end": e.get("end"),
            "location": e.get("location"),
            "hangout_link": e.get("hangoutLink"),
            "status": e.get("status"),  # "confirmed" | "cancelled"
            # Recurrence signals (used by the scoped-cancel flow to decide whether
            # to offer "this / following / series"): ``recurring_event_id`` is set
            # on an *instance* and points to its master; ``recurrence`` is the RRULE
            # list carried by a *master*.
            "recurring_event_id": e.get("recurringEventId"),
            "recurrence": e.get("recurrence"),
            "attendees": [
                {"email": (a.get("email") or "").lower(), "response_status": a.get("responseStatus")}
                for a in (e.get("attendees") or [])
            ],
        }

    def read_find_free_time(self, params: dict) -> dict:
        time_min = params.get("time_min")
        time_max = params.get("time_max")
        if not (time_min and time_max):
            raise IntegrationError("'time_min' and 'time_max' are required.")
        # Freebusy rejects naive ISO (no offset/Z). Normalize when callers forget.
        time_min = _ensure_rfc3339(time_min)
        time_max = _ensure_rfc3339(time_max)
        ids = params.get("calendar_ids") or ["primary"]
        resp = self._service().freebusy().query(body={
            "timeMin": time_min, "timeMax": time_max, "items": [{"id": i} for i in ids],
        }).execute()
        busy = {cid: cal.get("busy", []) for cid, cal in resp.get("calendars", {}).items()}
        return {"time_min": time_min, "time_max": time_max, "busy": busy}

    def _conflict_warnings(self, params: dict) -> list[dict]:
        """Non-blocking: a failed free/busy lookup must never stop scheduling."""
        start, end = params.get("start"), params.get("end")
        if not (start and end):
            return []
        try:
            schedule = self.read_find_free_time({
                "time_min": start, "time_max": end,
                "calendar_ids": [params.get("calendar_id", "primary")],
            })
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
        preview = {"summary": "Create calendar event", **self._build_event_body(params),
                   "calendar_id": params.get("calendar_id", "primary"),
                   "conflicts": self._conflict_warnings(params)}
        if params.get("add_meet"):
            preview["google_meet"] = "A Google Meet link will be added."
        return preview

    def _prepare_update(self, params: dict) -> dict:
        """Resolve to the series master and complete a partial recurrence change.

        Two jobs, both best-effort (a failed lookup must never block an update):

        * **Instance -> master.** A recurring hit resolved from a calendar search
          can be a single *instance* (id ``master_YYYYMMDDT...``). Patching that
          creates a one-off exception, not a series change — so we follow
          ``recurringEventId`` to the master and patch that instead. This is what
          keeps "move it to Tuesdays" from leaving a duplicate.
        * **Partial recurrence -> full rule.** "Make it Tuesday" changes only the
          day, so the compiled recurrence has no frequency. We read the master's
          current RRULE and merge the change onto it, so the patch REPLACES the
          old rule (weekly-Thursday) with the new one (weekly-Tuesday) rather
          than leaving the old recurrence untouched.
        """
        adding_attendees = params.get("attendees_mode") == "add" and bool(params.get("attendees"))
        removing_attendees = params.get("attendees_mode") == "remove" and bool(params.get("attendees"))
        event_id = params.get("event_id")
        if not event_id:
            return params
        cal_id = params.get("calendar_id", "primary")
        try:
            event = self._service().events().get(calendarId=cal_id, eventId=event_id).execute()
        except Exception:  # noqa: BLE001 - best-effort; never block the update
            # A failed read must NEVER let an attendee change fall through to a
            # PATCH that ships only the delta — Google would REPLACE the whole
            # guest list and silently drop everyone. Strip the attendee change
            # instead; the rest of the edit still applies.
            return {k: v for k, v in params.items() if k not in ("attendees", "attendees_mode")} \
                if (adding_attendees or removing_attendees) else params

        master = event
        if event.get("recurringEventId"):
            params = {**params, "event_id": event["recurringEventId"]}
            try:
                master = self._service().events().get(
                    calendarId=cal_id, eventId=event["recurringEventId"],
                ).execute()
            except Exception:  # noqa: BLE001
                master = event

        # Attendee ADD: union the new addresses onto the event's CURRENT guest
        # list (which lives on the master for a series), preserving each existing
        # attendee's responseStatus/organizer flags. Passed as `_attendees_objs`
        # so _build_event_body sends the merged roster rather than replacing it.
        if adding_attendees:
            invalid = [e for e in params.get("attendees") or [] if not _EMAIL_RE.match((e or "").strip())]
            if invalid:
                # Backstop, mirroring _build_event_body: a bare name here would
                # 400 ("Invalid attendee email"); it should have been resolved
                # upstream (attendee_resolution), so fail loud, don't 400 raw.
                raise IntegrationError(
                    "attendee is not an email address: " + ", ".join(map(str, invalid))
                )
            existing = master.get("attendees") or []
            seen = {(a.get("email") or "").lower() for a in existing}
            merged = list(existing)
            for e in params.get("attendees") or []:
                if e and e.lower() not in seen:
                    merged.append({"email": e})
                    seen.add(e.lower())
            params = {**params, "_attendees_objs": merged}

        # Attendee REMOVE: drop the named addresses from the CURRENT guest list
        # and PATCH the remainder (never the delta alone). Every other guest's
        # responseStatus/organizer flags are preserved by keeping their objects.
        if removing_attendees:
            drop = {(e or "").strip().lower() for e in params.get("attendees") or []}
            kept = [a for a in (master.get("attendees") or [])
                    if (a.get("email") or "").lower() not in drop]
            params = {**params, "_attendees_objs": kept}

        rec = params.get("recurrence")
        if isinstance(rec, dict) and not rec.get("freq"):
            existing = _recurrence_from_rrule(_first_rrule(master.get("recurrence")))
            if existing:
                params = {**params, "recurrence": _merge_recurrence(existing, rec)}
            elif rec.get("days_of_week"):
                # No existing rule to read, but a weekday change strongly implies
                # a weekly series — the common case for a day-only change.
                params = {**params, "recurrence": {**rec, "freq": "weekly"}}
            else:
                # Can't form a valid rule from the fragment — drop it rather than
                # send an incomplete recurrence the API would reject.
                params = {k: v for k, v in params.items() if k != "recurrence"}
        # Time-only / duration-only fields need the live event's date.
        params = _apply_partial_times(params, master)
        log.info(
            "calendar _prepare_update event_id=%s start=%s end=%s duration_minutes=%s "
            "start_time=%s end_time=%s",
            params.get("event_id"), params.get("start"), params.get("end"),
            params.get("duration_minutes"), params.get("start_time"), params.get("end_time"),
        )
        return params

    def preview_update_event(self, params: dict) -> dict:
        if not params.get("event_id"):
            raise IntegrationError("'event_id' is required.")
        params = self._prepare_update(params)
        return {"summary": "Update calendar event", "event_id": params["event_id"],
                "conflicts": self._conflict_warnings(params),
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
            # "all" so attendees actually receive a real invite email --
            # matches execute_cancel_event's existing "all" and Outlook's
            # equivalent (Graph sends invites by default with no suppression).
            sendUpdates="all",
        ).execute()
        return {
            "status": "created",
            "event_id": event.get("id"),
            "title": event.get("summary") or params.get("title"),
            "html_link": event.get("htmlLink"),
            "hangout_link": event.get("hangoutLink"),
            "start": params.get("start"),
            "end": params.get("end"),
            "attendees": [a.get("email") for a in (event.get("attendees") or []) if a.get("email")],
        }

    def execute_update_event(self, params: dict) -> dict:
        log.info(
            "calendar update request event_id=%s params_keys=%s start=%s end=%s "
            "start_time=%s end_time=%s duration_minutes=%s title=%s",
            params.get("event_id"), sorted(params.keys()),
            params.get("start"), params.get("end"),
            params.get("start_time"), params.get("end_time"),
            params.get("duration_minutes"), params.get("title"),
        )
        raw = dict(params)
        time_requested = any(
            raw.get(k) not in (None, "", [], {})
            for k in ("start", "end", "start_time", "end_time", "duration_minutes")
        )
        params = self._prepare_update(params)
        body = self._build_event_body(params)
        log.info("calendar update PATCH event_id=%s body=%s", params.get("event_id"), body)
        if time_requested and not (body.get("start") or body.get("end")):
            raise IntegrationError(
                "Couldn't apply the requested time change to this calendar event."
            )
        # Empty body is still sent for the attendee-stripped no-op path (live
        # read failed → drop the attendee delta rather than wipe the roster).
        event = self._service().events().patch(
            calendarId=params.get("calendar_id", "primary"),
            eventId=params["event_id"],
            body=body or {},
            # "all" so a newly-added/changed attendee actually gets notified --
            # see execute_create_event's identical comment.
            sendUpdates="all",
        ).execute()
        log.info(
            "calendar update response event_id=%s start=%s end=%s summary=%s",
            event.get("id"), event.get("start"), event.get("end"), event.get("summary"),
        )
        if params.get("start") and not _times_applied(params["start"], event.get("start")):
            raise IntegrationError(
                "Calendar did not apply the new start time "
                f"(wanted {params['start']}, got {event.get('start')})."
            )
        if params.get("end") and not _times_applied(params["end"], event.get("end")):
            raise IntegrationError(
                "Calendar did not apply the new end time "
                f"(wanted {params['end']}, got {event.get('end')})."
            )
        return {
            "status": "updated",
            "event_id": event.get("id"),
            "title": event.get("summary") or params.get("title"),
            "html_link": event.get("htmlLink"),
            # Echo Google's applied times (not the request) so success cards and
            # memory reflect what actually landed.
            "start": (event.get("start") or {}).get("dateTime")
                     or (event.get("start") or {}).get("date")
                     or params.get("start"),
            "end": (event.get("end") or {}).get("dateTime")
                   or (event.get("end") or {}).get("date")
                   or params.get("end"),
            # The rule actually applied (merged from the existing one for a
            # day-only change) so the confirmation can say "now on Tuesdays".
            "recurrence": params.get("recurrence"),
            # The event's live roster after the patch (Google echoes the full
            # list) so the success card shows "Current attendees" and memory
            # carries it for later "remove X" / "delete it" follow-ups.
            "attendees": [a.get("email") for a in (event.get("attendees") or []) if a.get("email")],
        }

    def execute_cancel_event(self, params: dict) -> dict:
        cal_id = params.get("calendar_id", "primary")
        event_id = params["event_id"]
        scope = (params.get("delete_scope") or "instance").lower()
        log.info(
            "calendar delete request event_id=%s calendar_id=%s scope=%s title=%s",
            event_id, cal_id, scope, params.get("title"),
        )

        # Plain single-event delete (the default and the non-recurring case):
        # no extra reads, exactly the original behaviour.
        if scope not in ("series", "following"):
            self._service().events().delete(
                calendarId=cal_id, eventId=event_id, sendUpdates="all",
            ).execute()
            log.info("calendar delete executed event_id=%s scope=instance", event_id)
            return {"status": "cancelled", "event_id": event_id,
                    "title": params.get("title"), "delete_scope": "instance"}

        # Scoped recurring delete: fetch the instance (and its master) so the
        # pure planner can decide delete-vs-truncate. Best-effort reads — on any
        # failure fall back to deleting the single event rather than erroring.
        try:
            event = self._service().events().get(calendarId=cal_id, eventId=event_id).execute()
        except Exception:  # noqa: BLE001
            event = {"id": event_id}
        master_id = event.get("recurringEventId")
        master = None
        if master_id:
            try:
                master = self._service().events().get(calendarId=cal_id, eventId=master_id).execute()
            except Exception:  # noqa: BLE001
                master = None

        plan = _plan_cancel(
            scope,
            event_id=event_id,
            recurring_event_id=master_id,
            instance_start=_event_start_dt(event),
            master_recurrence=(master or {}).get("recurrence"),
            master_start=_event_start_dt(master) if master else None,
        )
        if plan["op"] == "truncate":
            self._service().events().patch(
                calendarId=cal_id, eventId=plan["master_id"],
                body={"recurrence": plan["recurrence"]}, sendUpdates="all",
            ).execute()
        else:
            self._service().events().delete(
                calendarId=cal_id, eventId=plan["event_id"], sendUpdates="all",
            ).execute()
        return {"status": "cancelled", "event_id": event_id,
                "title": params.get("title"), "delete_scope": scope}
