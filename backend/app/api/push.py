"""Push device-registry API (US-E7-API-1).

Two endpoints let the native app register/unregister the device push token that
the server-side push engine (``app/push/push_service.py``) delivers to:

* ``POST /api/push/register``    {push_token, platform, timezone_offset_minutes} -> device
* ``POST /api/push/unregister``  {push_token} -> {unregistered: true}

The route layer only validates the request envelope, delegates to the service,
and maps a :class:`PushValidationError` to a structured 400. All business logic
(upsert, soft-delete, cap, quiet hours) lives in the service — mirroring the thin
``api/*`` + logic-module split used elsewhere (e.g. ``api/voice.py``).

Contract guarantees (CAT 15 / Security Requirements):
* Every success/validation response carries a ``request_id`` (and the
  ``X-Request-Id`` header); error bodies are ``{"error", "message", "request_id"}``.
  The 401 for a missing session comes from the shared ``login_required`` decorator
  and uses the standard auth envelope (same as every other secured endpoint).
* Every query is scoped to ``g.current_user`` — a token id from the body is never
  trusted, and another user's token is never read or exposed.
"""
from __future__ import annotations

import uuid

from flask import Blueprint, g, jsonify, request

from app.auth.session import login_required
from app.push.push_service import (
    PushValidationError,
    register_device_token,
    unregister_device_token,
)

push_bp = Blueprint("push", __name__, url_prefix="/api/push")


def _request_id() -> str:
    return uuid.uuid4().hex


def _ok(payload: dict, request_id: str, status: int = 200):
    resp = jsonify(payload)
    resp.status_code = status
    resp.headers["X-Request-Id"] = request_id
    return resp


def _err(slug: str, message: str, status: int, request_id: str):
    resp = jsonify({"error": slug, "message": message, "request_id": request_id})
    resp.status_code = status
    resp.headers["X-Request-Id"] = request_id
    return resp


def _json_body(request_id: str):
    """Parse a JSON object body. Returns ``(data, None)`` or ``(None, error_response)``."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return None, _err(
            "validation_error", "Request body must be a JSON object.", 400, request_id
        )
    return data, None


@push_bp.post("/register")
@login_required
def register_device():
    """Register (or update) this user's device push token."""
    request_id = _request_id()
    data, error = _json_body(request_id)
    if error:
        return error
    try:
        device = register_device_token(
            g.current_user,
            data.get("push_token"),
            data.get("platform"),
            data.get("timezone_offset_minutes"),
        )
    except PushValidationError as exc:
        return _err(exc.slug, exc.message, 400, request_id)
    return _ok(device.to_public_dict(), request_id, 200)


@push_bp.post("/unregister")
@login_required
def unregister_device():
    """Unregister (soft-delete) this user's device push token. Idempotent."""
    request_id = _request_id()
    data, error = _json_body(request_id)
    if error:
        return error
    push_token = data.get("push_token")
    if not isinstance(push_token, str) or not push_token.strip():
        return _err("validation_error", "'push_token' is required.", 400, request_id)
    unregister_device_token(g.current_user, push_token)
    # Idempotent + non-leaky: always report success once the token is well-formed,
    # whether or not a row actually matched (never reveals another user's token).
    return _ok({"unregistered": True}, request_id, 200)
