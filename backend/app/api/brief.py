"""Daily Brief API (US-E3-API-1).

Thin HTTP layer over ``brief_service`` — mirrors the ``api/automation.py`` (thin)
+ ``automation/*.py`` (logic) split used elsewhere in this codebase.
"""
from __future__ import annotations

from flask import Blueprint, current_app, g, jsonify, request

from app.auth.session import login_required
from app.brief.brief_service import get_daily_brief

brief_bp = Blueprint("brief", __name__, url_prefix="/api/brief")


@brief_bp.get("/daily")
@login_required
def daily_brief():
    """Today's Daily Brief for the signed-in user.

    Optional ``?date=YYYY-MM-DD`` overrides "today". For today, ``weather``,
    ``travel`` and ``greeting`` are populated (US-E3-API-2/-3); each degrades to
    ``null`` on missing config/location or an upstream failure.
    """
    try:
        brief = get_daily_brief(
            g.current_user,
            date=request.args.get("date"),
            tz_name=current_app.config.get("DEFAULT_TIMEZONE"),
            cache_ttl_seconds=current_app.config.get("BRIEF_CACHE_TTL_SECONDS", 900),
            include_knowledge=bool(current_app.config.get("KNOWLEDGE_SYNC_ENABLED")),
        )
    except ValueError:
        return jsonify({
            "error": "bad_request",
            "message": "'date' must be an ISO date (YYYY-MM-DD).",
        }), 400
    return jsonify(brief), 200
