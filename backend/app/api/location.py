"""Live location API.

The client pings the device position here (on a significant move or interval);
the assistant reads it everywhere else so it never has to ask "where are you?".
Storing only the latest fix — not a track — is a deliberate privacy choice
(see :class:`app.models.user_location.UserLocation`).
"""
from __future__ import annotations

from flask import Blueprint, g, jsonify, request

from app.auth.session import login_required
from app.models.user_location import UserLocation
from app.services import location_service

location_bp = Blueprint("location", __name__, url_prefix="/api/location")


@location_bp.post("/ping")
@login_required
def ping():
    """Store the user's latest device location.

    Body: ``{lat, lng, accuracy?, timezone?, captured_at?}`` (also accepts
    ``latitude``/``longitude``). A malformed body is a no-op, not an error, so a
    flaky GPS reading never breaks the client's tracking loop.
    """
    data = request.get_json(silent=True) or {}
    saved = location_service.save_location(
        g.current_user,
        data,
        accuracy=data.get("accuracy", data.get("accuracy_m")),
        timezone_name=data.get("timezone"),
        captured_at=data.get("captured_at") or data.get("at"),
    )
    if saved is None:
        return jsonify({"ok": False, "error": "invalid_location",
                        "message": "Coordinates were missing or out of range."}), 400
    return jsonify({"ok": True, "location": saved})


@location_bp.get("")
@login_required
def context():
    """The live user context: coordinates, cached address, city/country,
    timezone and how fresh the fix is."""
    return jsonify(location_service.current_context(g.current_user))


@location_bp.delete("")
@login_required
def clear():
    """Forget the stored location (user turned tracking off / privacy)."""
    deleted = UserLocation.objects(user_id=str(g.current_user.id)).delete()
    return jsonify({"ok": True, "cleared": bool(deleted)})
