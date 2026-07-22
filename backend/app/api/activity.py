"""Product activity log API (US-E5-API-1, Epic E5).

Read-only feed of approved writes and suggestion outcomes, scoped to
``g.current_user``. Distinct from `app/api/audit.py` (`GET /api/audit/logs`)
— see `app/models/activity_log.py` for why the two are separate.
"""
from __future__ import annotations

from flask import Blueprint, g, jsonify

from app.api.params import int_arg
from app.auth.session import login_required
from app.services import activity_log_service as svc

activity_bp = Blueprint("activity", __name__, url_prefix="/api/activity")


@activity_bp.get("")
@login_required
def list_activity():
    """Most recent activity entries for the signed-in user, newest first."""
    limit = int_arg("limit", default=50, maximum=200, minimum=1)
    entries = svc.list_activity(g.current_user, limit=limit)
    return jsonify({"activity": [entry.to_public_dict() for entry in entries]})
