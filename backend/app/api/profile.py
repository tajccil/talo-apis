"""Household profile API (US-E2-API-1, US-E2-API-2) and the GDPR erasure
endpoint (US-E2-API-3).

All routes are per-user and scoped to ``g.current_user``; a ``user_id`` is never
read from the request body. ``GET`` is side-effect free (returns a default when
no profile exists); ``PUT`` upserts the single profile row and rejects an invalid
payload with a structured 400 rather than a partial save.
"""
from __future__ import annotations

from flask import Blueprint, g, jsonify, request

from app.auth.session import login_required
from app.services import erasure_service, profile_service

profile_bp = Blueprint("profile", __name__, url_prefix="/api/profile")


def _err(slug: str, message: str, status: int, **extra):
    return jsonify({"error": slug, "message": message, **extra}), status


@profile_bp.get("")
@login_required
def get_profile():
    """The current user's profile, or a default (unsaved) profile if none yet.

    The response carries ``exists: false`` in the default case so the client can
    tell an onboarding-first-run apart from a saved profile.
    """
    return jsonify(profile_service.get_or_default(g.current_user)), 200


@profile_bp.put("")
@login_required
def put_profile():
    """Create or update the user's profile. ``display_name`` is required."""
    data = request.get_json(silent=True) or {}
    profile, errors = profile_service.upsert_profile(g.current_user, data)
    if errors:
        return _err(
            "validation_error",
            "The profile could not be saved. Please correct the highlighted fields.",
            400,
            details=errors,
        )
    return jsonify({**profile.to_public_dict(), "exists": True}), 200


@profile_bp.delete("/erasure")
@login_required
def erase_account():
    """Erase the household data for the current user (GDPR / CAT 12).

    Verified by requiring the caller to re-type their own email in the body
    (``{"confirm_email": "<their email>"}``) — a universal confirmation that
    works for both password and OAuth-only accounts. On success the household
    data is hard-deleted, a non-personal audit record is written, and every
    active session for the user is invalidated (the current token 401s
    immediately afterward).
    """
    data = request.get_json(silent=True) or {}
    confirm_email = data.get("confirm_email")
    if not isinstance(confirm_email, str) or not confirm_email.strip():
        return _err(
            "confirmation_required",
            "Re-enter your account email in 'confirm_email' to confirm erasure.",
            400,
        )
    if confirm_email.strip().lower() != (g.current_user.email or "").strip().lower():
        return _err(
            "confirmation_mismatch",
            "The confirmation email does not match your account email.",
            400,
        )

    summary = erasure_service.erase_user_data(g.current_user)
    return jsonify({
        "erased": True,
        "deleted_counts": summary["deleted_counts"],
        "message": "Your household data has been erased and all sessions signed out.",
    }), 200
