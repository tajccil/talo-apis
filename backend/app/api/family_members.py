"""Family-member CRUD API (US-E2-API-1).

Every route is scoped to ``g.current_user``. A member that is unknown, owned by
another user, or already soft-deleted returns 404 (existence is never leaked).
"""
from __future__ import annotations

from flask import Blueprint, g, jsonify, request

from app.auth.session import login_required
from app.services import family_member_service as svc

family_members_bp = Blueprint("family_members", __name__, url_prefix="/api/family-members")


def _err(slug: str, message: str, status: int, **extra):
    return jsonify({"error": slug, "message": message, **extra}), status


def _validation_error(errors: dict):
    return _err(
        "validation_error",
        "The family member could not be saved. Please correct the highlighted fields.",
        400,
        details=errors,
    )


@family_members_bp.get("")
@login_required
def list_family_members():
    """All non-deleted family members for the user (oldest first)."""
    members = svc.list_members(g.current_user)
    return jsonify({"family_members": [m.to_public_dict() for m in members]}), 200


@family_members_bp.post("")
@login_required
def create_family_member():
    """Add a family member. ``name`` is required."""
    data = request.get_json(silent=True) or {}
    member, errors = svc.create_member(g.current_user, data)
    if errors:
        return _validation_error(errors)
    return jsonify(member.to_public_dict()), 201


@family_members_bp.patch("/<member_id>")
@login_required
def update_family_member(member_id):
    """Partially update a family member (owner only)."""
    member = svc.get_member(g.current_user, member_id)
    if member is None:
        return _err("not_found", "Family member not found.", 404)
    data = request.get_json(silent=True) or {}
    member, errors = svc.apply_update(member, data)
    if errors:
        return _validation_error(errors)
    return jsonify(member.to_public_dict()), 200


@family_members_bp.delete("/<member_id>")
@login_required
def delete_family_member(member_id):
    """Soft-delete a family member (stamps ``deleted_at``; not a hard delete)."""
    if not svc.soft_delete_member(g.current_user, member_id):
        return _err("not_found", "Family member not found.", 404)
    return jsonify({"deleted": True, "id": member_id}), 200
