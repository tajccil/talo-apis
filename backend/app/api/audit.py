"""Read-only audit log API. Each user can only see their own entries."""
from __future__ import annotations

from flask import Blueprint, g, jsonify

from app.api.params import int_arg
from app.auth.session import login_required
from app.models import AuditLog

audit_bp = Blueprint("audit", __name__, url_prefix="/api/audit")


@audit_bp.get("/logs")
@login_required
def list_logs():
    """Most recent audit entries for the signed-in user, newest first."""
    limit = int_arg("limit", default=50, maximum=200, minimum=1)
    logs = AuditLog.objects(user_id=str(g.current_user.id)).order_by("-created_at").limit(limit)
    return jsonify({"logs": [entry.to_public_dict() for entry in logs]})
