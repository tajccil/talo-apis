"""Household profile API (US-E2-API-1, US-E2-API-2) and the GDPR erasure
endpoint (US-E2-API-3).

All routes are per-user and scoped to ``g.current_user``; a ``user_id`` is never
read from the request body. ``GET`` is side-effect free (returns a default when
no profile exists); ``PUT`` upserts the single profile row and rejects an invalid
payload with a structured 400 rather than a partial save.
"""
from __future__ import annotations

from flask import Blueprint, g, jsonify, request

from app.auth.password_service import verify_password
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
    """Permanently erase the household data for the current user (GDPR / CAT 12).

    A *verified* erasure request: the caller re-confirms their identity before
    the irreversible delete. Because identity can be a password OR an OAuth
    provider (see ``User``), re-confirmation adapts to the account type so the
    right to erasure works for *every* user, not just password accounts:

    - **Password accounts** (``password_hash`` set) supply their password in the
      body (``{"password": "..."}``), validated with ``verify_password``.
    - **OAuth-only accounts** (no ``password_hash``) have no password to check, so
      they re-confirm by typing their own email address
      (``{"confirm_email": "..."}``), matched case-insensitively against the
      session user's ``email``. The session cookie already proves the OAuth
      login; the typed email is the deliberate "yes, really" step.

    On success every household document owned by the user is HARD-deleted (no
    soft-retention, including children's records with a ``date_of_birth``), a
    single non-personal audit record is written, and all active sessions are
    invalidated (the current token 401s on its next request).

    The ``User`` record itself is deliberately left in place (out of scope per
    the issue).
    """
    data = request.get_json(silent=True) or {}
    if g.current_user.password_hash:
        password = data.get("password")
        if not isinstance(password, str) or not verify_password(
            g.current_user.password_hash, password
        ):
            return jsonify({"error": "Password verification failed."}), 403
    else:
        # OAuth-only account: re-confirm by typing the account email.
        confirm_email = data.get("confirm_email")
        account_email = (g.current_user.email or "").strip().lower()
        if (
            not isinstance(confirm_email, str)
            or confirm_email.strip().lower() != account_email
            or not account_email
        ):
            return jsonify({"error": "Email confirmation failed."}), 403

    erasure_service.erase_user_data(g.current_user)
    return jsonify({
        "success": True,
        "message": "Account data erased successfully.",
    }), 200
