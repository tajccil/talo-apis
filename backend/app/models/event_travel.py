"""Persisted travel enrichment for calendar events (Epic E3).

Written after create/update when a destination is resolved; read by the Daily
Brief so ``travel`` stays populated even if Places/Routes is slow on the next
brief load or the calendar location string differs slightly from the cache key.
"""
from __future__ import annotations

from datetime import datetime

from mongoengine import DateTimeField, DictField, Document, StringField

from app.models.types import utcnow


class EventTravel(Document):
    meta = {
        "collection": "event_travel",
        "indexes": [
            {"fields": ["user_id", "event_id"], "unique": True},
            {"fields": ["user_id", "start_time"]},
        ],
    }

    user_id = StringField(required=True)
    event_id = StringField(required=True)
    destination = StringField(required=True)
    start_time = StringField()  # ISO arrive-by / event start
    travel = DictField(required=True)  # plan_travel payload
    place = DictField()  # optional slim Places match
    updated_at = DateTimeField(default=utcnow)


def save_event_travel(
    user,
    *,
    event_id: str,
    destination: str,
    start_time: str | None,
    travel: dict,
    place: dict | None = None,
) -> None:
    """Upsert travel metadata for one calendar event. Best-effort; never raises."""
    if not user or not event_id or not destination or not travel:
        return
    try:
        uid = str(user.id)
        doc = EventTravel.objects(user_id=uid, event_id=str(event_id)).first()
        if doc is None:
            doc = EventTravel(user_id=uid, event_id=str(event_id))
        doc.destination = destination
        doc.start_time = start_time
        doc.travel = travel
        doc.place = place or {}
        doc.updated_at = utcnow()
        doc.save()
    except Exception:  # noqa: BLE001
        pass


def get_event_travel(user, event_id: str) -> dict | None:
    """Return stored travel dict for an event, or None."""
    if not user or not event_id:
        return None
    try:
        doc = EventTravel.objects(user_id=str(user.id), event_id=str(event_id)).first()
        if not doc or not doc.travel:
            return None
        return dict(doc.travel)
    except Exception:  # noqa: BLE001
        return None


def travel_for_upcoming_events(user, events: list[dict], now_utc: datetime) -> dict | None:
    """First upcoming event that has saved travel metadata (start >= now)."""
    from app.travel.travel_planner import _parse_dt

    if not user:
        return None
    try:
        for ev in events or []:
            eid = ev.get("id") or ev.get("event_id")
            starts = _parse_dt(ev.get("start_time") or ev.get("start"))
            if not eid or not starts or starts < now_utc:
                continue
            stored = get_event_travel(user, eid)
            if not stored:
                continue
            stored_arrive = stored.get("arrive_by")
            if stored_arrive:
                stored_dt = _parse_dt(stored_arrive)
                if stored_dt and abs((stored_dt - starts).total_seconds()) > 120:
                    continue  # stale vs current start — let planner recompute
            return stored
    except Exception:  # noqa: BLE001
        return None
    return None
