"""Read-only audit log API. Each user can only see their own entries."""
from __future__ import annotations

from flask import Blueprint, g, jsonify, request

from app.auth.session import login_required
from app.models import AuditLog

audit_bp = Blueprint("audit", __name__, url_prefix="/api/audit")


@audit_bp.get("/logs")
@login_required
def list_logs():
    limit = min(int(request.args.get("limit", 50) or 50), 200)
    logs = (
        AuditLog.query.filter_by(user_id=g.current_user.id)
        .order_by(AuditLog.created_at.desc())
        .limit(limit)
        .all()
    )
    return jsonify({"logs": [entry.to_public_dict() for entry in logs]})
