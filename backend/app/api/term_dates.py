"""Term dates API — extract school term dates from an upload, then confirm-to-save.

Two endpoints (US-E8-API-1):

* ``POST /api/term-dates/extract``  {attachment_id} -> {candidates, children, ambiguous_child, auto_assigned_family_member_id}
* ``POST /api/term-dates/confirm``  {family_member_id, term_dates:[...]} -> {family_member_id, term_dates}

The mandatory confirm step is honoured structurally: ``/extract`` reads and
returns candidates but persists NOTHING, and ``/confirm`` is the only writer — so
an unconfirmed extraction can never end up saved. The route layer only validates
the request envelope and maps outcomes to HTTP; all logic lives in
``term_date_service``.

Contract (CAT 15): every response carries a ``request_id`` (and the
``X-Request-Id`` header); error bodies are ``{"error", "message", "request_id"}``
and never a stack trace. Ownership failures return **404** (existence is never
leaked), matching the family-members convention.
"""
from __future__ import annotations

import uuid

from flask import Blueprint, current_app, g, jsonify, request

from app.auth.session import login_required
from app.services import family_member_service, term_date_service

term_dates_bp = Blueprint("term_dates", __name__, url_prefix="/api/term-dates")


def _request_id() -> str:
    return uuid.uuid4().hex


def _ok(payload: dict, request_id: str, status: int = 200):
    resp = jsonify(payload)
    resp.status_code = status
    resp.headers["X-Request-Id"] = request_id
    return resp


def _err(slug: str, message: str, status: int, request_id: str, **extra):
    body = {"error": slug, "message": message, "request_id": request_id}
    body.update(extra)
    resp = jsonify(body)
    resp.status_code = status
    resp.headers["X-Request-Id"] = request_id
    return resp


def _json_body(request_id: str):
    """Parse a JSON object body. Returns ``(data, None)`` or ``(None, error_response)``."""
    if not request.is_json:
        return None, _err(
            "validation_error", "Request Content-Type must be application/json.", 400, request_id
        )
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return None, _err("validation_error", "Request body must be a JSON object.", 400, request_id)
    return data, None


@term_dates_bp.post("/extract")
@login_required
def extract():
    """Extract candidate term dates from an uploaded attachment. Persists nothing."""
    request_id = _request_id()
    data, error = _json_body(request_id)
    if error:
        return error

    attachment_id = data.get("attachment_id")
    if not isinstance(attachment_id, str) or not attachment_id.strip():
        return _err("validation_error", "'attachment_id' is required.", 400, request_id)

    result = term_date_service.extract_candidates(g.current_user, current_app.config, attachment_id)
    if result is None:
        # Not a valid, owned, existing attachment — 404 (existence not leaked).
        return _err("not_found", "Attachment not found.", 404, request_id)
    return _ok(result, request_id)


@term_dates_bp.post("/confirm")
@login_required
def confirm():
    """Persist the parent-confirmed term dates onto their child's family-member doc."""
    request_id = _request_id()
    data, error = _json_body(request_id)
    if error:
        return error

    family_member_id = data.get("family_member_id")
    if not isinstance(family_member_id, str) or not family_member_id.strip():
        return _err("validation_error", "'family_member_id' is required.", 400, request_id)

    # Ownership check FIRST (before validating body content) so a cross-user or
    # unknown member always returns 404 and never leaks via a validation message.
    member = family_member_service.get_member(g.current_user, family_member_id.strip())
    if member is None:
        return _err("not_found", "Family member not found.", 404, request_id)

    term_dates, errors = term_date_service.validate_term_dates(data.get("term_dates"))
    if errors:
        return _err("validation_error", "One or more term dates are invalid.", 400, request_id,
                    details=errors)

    member = term_date_service.replace_term_dates(member, term_dates)
    return _ok(
        {
            "family_member_id": str(member.id),
            "term_dates": [td.to_public_dict() for td in member.term_dates],
        },
        request_id,
    )
