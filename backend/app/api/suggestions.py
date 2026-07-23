"""Suggestion lifecycle API (US-E4-API-1, Epic E4 — Generic Suggestion Engine).

Every route is scoped to ``g.current_user`` — a suggestion unknown or owned by
another user returns 404 (existence is never leaked).
"""
from __future__ import annotations

from flask import Blueprint, current_app, g, jsonify, request

from app.auth.session import login_required
from app.services import suggestion_service as svc

suggestions_bp = Blueprint("suggestions", __name__, url_prefix="/api/suggestions")


def _err(slug: str, message: str, status: int, **extra):
    return jsonify({"error": slug, "message": message, **extra}), status


def _transition_response(suggestion, error: str | None):
    if error == "not_found":
        return _err("not_found", "Suggestion not found.", 404)
    if error:
        return _err("invalid_transition", error, 409)
    return jsonify(suggestion.to_public_dict()), 200


@suggestions_bp.post("/generate")
@login_required
def generate_suggestion():
    """Run the suggestion engine now and return the winner (or ``null`` if
    no rule fired). Manual/on-demand trigger -- the Daily Brief (US-E3-API-1)
    also runs this itself on every load via its own additive integration."""
    from app.automation.suggestion_engine import run_suggestion_engine
    from app.brief.full_brief import get_full_brief

    brief_context = get_full_brief(g.current_user)
    suggestion = run_suggestion_engine(g.current_user, current_app.config, brief_context)
    return jsonify({"suggestion": suggestion.to_public_dict() if suggestion else None}), 200


@suggestions_bp.get("")
@login_required
def list_suggestions():
    """This user's suggestions, newest first (resurfaces due-snoozed ones).
    Optional ``?status=`` filters to one status; archived suggestions are
    excluded unless ``?include_archived=true``."""
    status = request.args.get("status") or None
    include_archived = (request.args.get("include_archived") or "").lower() == "true"
    items = svc.list_suggestions(g.current_user, status=status, include_archived=include_archived)
    return jsonify({"suggestions": [s.to_public_dict() for s in items]}), 200


@suggestions_bp.post("/<suggestion_id>/view")
@login_required
def view_suggestion(suggestion_id):
    """Mark a suggestion as viewed."""
    suggestion, error = svc.view(g.current_user, suggestion_id)
    return _transition_response(suggestion, error)


@suggestions_bp.post("/<suggestion_id>/accept")
@login_required
def accept_suggestion(suggestion_id):
    """Accept a suggestion and run its intended READ action when available.

    Lifecycle status becomes ``accepted`` (then ``completed`` when execution
    succeeds). Execution reuses collect / tool_registry — never a new router.
    Response keeps the public suggestion fields and adds optional ``execution``.
    """
    from app.automation import suggestion_execution

    suggestion, error = svc.accept(g.current_user, suggestion_id)
    if error == "not_found":
        return _err("not_found", "Suggestion not found.", 404)
    if error:
        return _err("invalid_transition", error, 409)

    execution = suggestion_execution.run_action(
        g.current_user, current_app.config, suggestion,
    )
    if suggestion_execution.should_complete(execution):
        completed, complete_error = svc.complete(g.current_user, suggestion_id)
        if completed is not None and not complete_error:
            suggestion = completed
        # If complete fails (shouldn't from accepted), still return accepted + execution.

    body = suggestion.to_public_dict()
    body["execution"] = execution
    return jsonify(body), 200


@suggestions_bp.post("/<suggestion_id>/complete")
@login_required
def complete_suggestion(suggestion_id):
    """Mark an already-accepted suggestion as completed."""
    suggestion, error = svc.complete(g.current_user, suggestion_id)
    return _transition_response(suggestion, error)


@suggestions_bp.post("/<suggestion_id>/dismiss")
@login_required
def dismiss_suggestion(suggestion_id):
    """Dismiss a suggestion (the user doesn't want it)."""
    suggestion, error = svc.dismiss(g.current_user, suggestion_id)
    return _transition_response(suggestion, error)


@suggestions_bp.post("/<suggestion_id>/snooze")
@login_required
def snooze_suggestion(suggestion_id):
    """Snooze a suggestion until a given time. Body: ``{"until": "<iso datetime>"}``."""
    data = request.get_json(silent=True) or {}
    suggestion, error = svc.snooze(g.current_user, suggestion_id, data.get("until"))
    if error and error not in ("not_found",) and "Cannot move" not in error:
        return _err("bad_request", error, 400)
    return _transition_response(suggestion, error)


@suggestions_bp.post("/<suggestion_id>/expire")
@login_required
def expire_suggestion(suggestion_id):
    """Force-expire a suggestion (e.g. its opportunity window has passed)."""
    suggestion, error = svc.expire(g.current_user, suggestion_id)
    return _transition_response(suggestion, error)


@suggestions_bp.post("/<suggestion_id>/archive")
@login_required
def archive_suggestion(suggestion_id):
    """Hide a suggestion from the default list view. Works from any status --
    orthogonal to the lifecycle status, same as a soft-delete elsewhere."""
    suggestion, error = svc.archive(g.current_user, suggestion_id)
    return _transition_response(suggestion, error)
