"""Daily Brief API (US-E3-API-1).

Thin HTTP layer over ``brief_service`` — mirrors the ``api/automation.py`` (thin)
+ ``automation/*.py`` (logic) split used elsewhere in this codebase.
"""
from __future__ import annotations

from flask import Blueprint, current_app, g, jsonify, request

from app.auth.session import login_required
from app.brief.brief_service import get_daily_brief
from app.brief.full_brief import get_full_brief
from app.push.push_service import send_push_if_enabled

brief_bp = Blueprint("brief", __name__, url_prefix="/api/brief")


@brief_bp.get("")
@login_required
def full_brief():
    """The full Daily Brief for the signed-in user (Epic E3), plus an
    additive ``topSuggestion`` (Epic E4 — Generic Suggestion Engine).

    An intelligent, whole-day overview combining calendar, tasks, reminders,
    read-only email, weather, travel, a personalised greeting, a summary, and
    data-driven suggestions. Optional ``?date=YYYY-MM-DD`` overrides "today";
    weather/travel are populated for today only.

    Every section is best-effort: a missing provider, missing location, or an
    upstream failure degrades that section to empty/null — the endpoint always
    returns 200 with a complete, valid JSON envelope (never a partial body or a
    5xx because a third party is down). A malformed ``date`` returns 400.
    """
    try:
        brief = get_full_brief(
            g.current_user,
            date=request.args.get("date"),
            tz_name=current_app.config.get("DEFAULT_TIMEZONE"),
            cache_ttl_seconds=current_app.config.get("BRIEF_CACHE_TTL_SECONDS", 900),
            section_timeout=current_app.config.get("BRIEF_SECTION_TIMEOUT_SECONDS", 6.0),
            parallel=current_app.config.get("BRIEF_PARALLEL_ENABLED", True),
            suggestion_config=current_app.config,
        )
    except ValueError:
        return jsonify({
            "error": "bad_request",
            "message": "'date' must be an ISO date (YYYY-MM-DD).",
        }), 400
    # US-E7-API-1: proactive "brief ready" push. Additive and fully guarded — a
    # no-op while PUSH_ENABLED is off (the shipped default), and any failure is
    # swallowed so it can NEVER alter or break the brief response. Does not touch
    # the brief payload or any brief business logic.
    try:
        send_push_if_enabled(
            g.current_user,
            "brief_ready",
            "Your Daily Brief is ready",
            "Here's your day at a glance.",
        )
    except Exception:  # noqa: BLE001 -- push must never affect brief generation
        current_app.logger.warning("brief push trigger failed", exc_info=True)
    return jsonify(brief), 200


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
