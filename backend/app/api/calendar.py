"""Calendar API: iOS EventKit sync (US-E1-API-6) and the unified events feed
(US-E1-API-5). Both are per-user and require an authenticated session.
"""
from __future__ import annotations

from flask import Blueprint, g, jsonify, request

from app.auth.session import login_required
from app.calendar import calendar_aggregator
from app.models import IosSyncedEvent
from app.models.types import utcnow

calendar_bp = Blueprint("calendar", __name__, url_prefix="/api/calendar")


def _err(slug: str, message: str, status: int):
    return jsonify({"error": slug, "message": message}), status


# --- Unified events feed (US-E1-API-5) -----------------------------------
@calendar_bp.get("/events")
@login_required
def unified_events():
    """Merged, deduped, time-sorted events across Google, Outlook, and iOS.

    Query params: ``start`` and ``end`` (ISO 8601). Both optional — defaults to a
    7-day window from now. Returns ``{"events": [...], "count": n}``; a provider
    outage degrades gracefully (that provider is skipped, others still return),
    and no connected calendars yields an empty list, not an error.
    """
    start = request.args.get("start") or None
    end = request.args.get("end") or None
    events = calendar_aggregator.get_unified_events(g.current_user, start, end)
    return jsonify({"events": events, "count": len(events)}), 200


# --- iOS EventKit sync (US-E1-API-6) -------------------------------------
@calendar_bp.post("/ios-sync")
@login_required
def ios_sync():
    """Replace the user's device-synced events with the posted EventKit snapshot.

    Body: ``{"events": [{"title","start_time","end_time","location?"}, ...]}``.
    Full-replace semantics: prior rows are soft-deleted and the batch inserted
    fresh, so re-syncing the same device never duplicates rows. All events are
    validated before any write (no partial writes).
    """
    data = request.get_json(silent=True) or {}
    events = data.get("events")
    if not isinstance(events, list):
        return _err("invalid_payload", "'events' must be a list.", 400)

    cleaned = []
    for index, event in enumerate(events):
        if not isinstance(event, dict):
            return _err("invalid_event", f"Event at index {index} must be an object.", 400)
        title = event.get("title")
        start = event.get("start_time")
        end = event.get("end_time")
        if not (_nonempty_str(title) and _nonempty_str(start) and _nonempty_str(end)):
            return _err(
                "invalid_event",
                f"Event at index {index} needs non-empty title, start_time, and end_time.",
                400,
            )
        location = event.get("location")
        cleaned.append({
            "title": title.strip(),
            "start_time": start.strip(),
            "end_time": end.strip(),
            "location": location.strip() if isinstance(location, str) and location.strip() else None,
        })

    uid = str(g.current_user.id)
    now = utcnow()
    # Full replace: soft-delete the previous live batch, then insert the new one.
    for row in IosSyncedEvent.objects(user_id=uid, deleted_at=None):
        row.deleted_at = now
        row.updated_at = now
        row.save()
    for item in cleaned:
        IosSyncedEvent(user_id=uid, created_at=now, updated_at=now, **item).save()

    return jsonify({"synced": len(cleaned), "provider": "ios"}), 200


def _nonempty_str(value) -> bool:
    return isinstance(value, str) and bool(value.strip())
