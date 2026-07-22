"""OpenAPI 3.1 spec and Swagger UI.

The spec is derived from ``app.url_map`` at request time, so a new route shows
up in the docs the moment it is registered -- there is no second list to keep in
sync. Operations are marked secured by reading ``__login_required__``, which
``login_required`` stamps onto the view function.

Only what cannot be introspected is declared by hand: request bodies in
``_OVERLAY``, query parameters, and the enums that make Swagger UI render a
dropdown instead of a free-text box.

Served at ``/api/docs`` and ``/api/swagger`` (interactive Swagger UI),
``/api/openapi.json`` (the spec), and ``/api/developer/routes`` (a flat JSON list
of every registered route — method + path — for debugging "is it mounted?").
Set ``ENABLE_API_DOCS=false`` to remove all of these routes.

Because the spec (and the routes list) are derived from ``app.url_map`` at
request time, every registered blueprint is included automatically — there is no
second list to maintain. The reference SPA's ``/explorer`` fetches
``/api/openapi.json`` and renders the same live set, so a new endpoint appears in
both Swagger and the Explorer with zero manual configuration.
"""
from __future__ import annotations

import re

from flask import Blueprint, current_app, jsonify, render_template_string

from app.auth.password_service import MIN_PASSWORD_LENGTH

docs_bp = Blueprint("docs", __name__, url_prefix="/api")

# Flask "<int:workflow_id>" / "<service>" -> OpenAPI "{workflow_id}" / "{service}"
_PARAM_RE = re.compile(r"<(?:[^:<>]+:)?([^<>]+)>")

# --- Enumerations -------------------------------------------------------
# Kept in step with their sources by test_openapi_docs.py, which imports the
# real registries and fails if these drift.
SERVICES = [
    "gmail", "contacts", "calendar", "tasks", "meet", "maps", "weather", "travel",
    "outlook_calendar", "outlook_mail", "outlook_contacts", "microsoft_todo",
    "onenote", "microsoft_teams",
]
CHAT_ROLES = ["user", "assistant"]
TRAVEL_MODES = ["DRIVE", "WALK", "BICYCLE", "TRANSIT"]

_OBJECT_ID = {
    "type": "string",
    "pattern": "^[0-9a-fA-F]{24}$",
    "description": "24-character hex ObjectId.",
}

# Path parameters are discovered automatically; these give them real schemas so
# `service` renders as a dropdown rather than a text box.
_PATH_PARAM_SCHEMAS: dict[str, dict] = {
    "service": {"type": "string", "enum": SERVICES},
    "workflow_id": _OBJECT_ID,
    "conversation_id": _OBJECT_ID,
    "attachment_id": _OBJECT_ID,
    "job_id": _OBJECT_ID,
    "member_id": _OBJECT_ID,
}

_TAG_DESCRIPTIONS = {
    "activity": "Product-facing feed of approved writes and suggestion outcomes "
                "(Epic E5) -- distinct from the internal audit trail below.",
    "audit": "Read-only audit trail, scoped to the signed-in user.",
    "auth": "Registration, sign-in, and OAuth sign-in flows.",
    "billing": "Stripe subscription billing and the day-7 paywall (Epic E7). Day-7 "
               "nudge/hard-block status, Stripe Checkout, and the Stripe webhook. "
               "Both paywall flags default OFF — no user is gated until enabled.",
    "automation": "Workflow interpretation, approval, and execution.",
    "brief": "The Daily Brief home-screen feed: calendar, tasks, reminders, read-only "
             "email, weather, travel, greeting, summary, and suggestions.",
    "calendar": "Unified calendar across Google, Microsoft, and iOS.",
    "chat": "Conversations, messages, and attachments.",
    "connections": "Connect and revoke third-party accounts.",
    "docs": "This documentation and its OpenAPI spec.",
    "google_oauth": "Google OAuth redirect endpoints.",
    "jobs": "Async LLM jobs: poll status, cancel, and stream progress for work "
            "offloaded off the HTTP request path.",
    "location": "Live device-location tracking: the latest fix per user, powering travel planning.",
    "maps": "Directions, places search, geocoding, nearby search, and static maps.",
    "memory": "Long-term user memory: stable facts the assistant remembers across conversations.",
    "microsoft_oauth": "Microsoft OAuth redirect endpoints.",
    "profile": "Household profile (display name, partner, locale/country/postcode) and "
               "the GDPR account-erasure endpoint.",
    "push": "Device push-token registry (Epic E7). Register/unregister the device that "
            "receives proactive notifications, delivered within a 2/day cap and "
            "21:00-07:00 device-local quiet hours.",
    "family_members": "Household family members (children, partner) with ages and schools.",
    "suggestions": "Proactive suggestion lifecycle (Epic E4): list, view, accept, "
                   "dismiss, snooze, expire, and archive.",
    "term_dates": "School term-date extraction from an uploaded PDF/photo and the "
                  "confirm-to-save step (Epic E8).",
    "system": "Health and diagnostics.",
    "voice": "Speech-to-text and text-to-speech behind a pluggable provider "
             "(a local stub by default; Google/Azure/OpenAI/ElevenLabs pluggable).",
    "weather": "Current conditions and multi-day forecast (server-side provider call).",
}

_ERROR_SCHEMA = {
    "type": "object",
    "properties": {"error": {"type": "string"}, "message": {"type": "string"}},
}


# --- Small builders -----------------------------------------------------
def _body(properties: dict, required: list[str] | None = None) -> dict:
    schema: dict = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return {"required": bool(required), "content": {"application/json": {"schema": schema}}}


def _q(name: str, schema: dict, description: str = "", required: bool = False) -> dict:
    param = {"name": name, "in": "query", "required": required, "schema": schema}
    if description:
        param["description"] = description
    return param


_STR = {"type": "string"}
_OBJ = {"type": "object", "additionalProperties": True}
_RETURN_TO = _q("return_to", _STR, "Client URL to bounce back to. Must be an allowed origin.")

# OAuth providers redirect here; the browser supplies these, not the caller.
_OAUTH_CALLBACK_PARAMS = [
    _q("code", _STR, "Authorization code issued by the provider."),
    _q("state", _STR, "Opaque encrypted state minted when the flow started."),
    _q("error", _STR, "Present instead of `code` when the user denies consent."),
]


# Hand-declared request bodies and query parameters, keyed by (path, method).
# Path parameters are added automatically and must not be repeated here.
_OVERLAY: dict[tuple[str, str], dict] = {
    # --- auth ---
    ("/api/auth/register", "post"): {
        "requestBody": _body(
            {
                "email": {"type": "string", "format": "email"},
                "password": {"type": "string", "format": "password", "minLength": MIN_PASSWORD_LENGTH},
                "display_name": {"type": "string", "description": "Defaults to the email local-part."},
            },
            ["email", "password"],
        ),
        "responses": {"201": {"description": "User created; returns a session JWT and the user."}},
    },
    ("/api/auth/login", "post"): {
        "requestBody": _body(
            {
                "email": {"type": "string", "format": "email"},
                "password": {"type": "string", "format": "password"},
            },
            ["email", "password"],
        ),
        "responses": {"200": {"description": "Returns a session JWT and the user."}},
    },
    ("/api/auth/forgot-password", "post"): {
        "requestBody": _body({"email": {"type": "string", "format": "email"}}, ["email"]),
        "responses": {"200": {"description": "Always 200, whether or not the email exists."}},
    },
    ("/api/auth/reset-password", "post"): {
        "requestBody": _body(
            {
                "token": {"type": "string", "description": "Single-use token from the reset email."},
                "new_password": {"type": "string", "format": "password", "minLength": MIN_PASSWORD_LENGTH},
            },
            ["token", "new_password"],
        ),
    },
    ("/api/auth/google/mobile", "post"): {
        "requestBody": _body(
            {"id_token": {"type": "string", "description": "Google ID token from the native SDK."}},
            ["id_token"],
        ),
    },
    ("/api/auth/apple/mobile", "post"): {
        "requestBody": _body(
            {"identity_token": {"type": "string", "description": "Apple identity token."}},
            ["identity_token"],
        ),
    },
    ("/api/auth/login/google", "get"): {
        "parameters": [_RETURN_TO],
        "responses": {"200": {"description": "`{\"authorization_url\": \"...\"}`"}},
    },
    ("/api/auth/signin/microsoft", "get"): {
        "description": (
            "'Continue with Microsoft'. Creates or signs in a user and needs **no** session. "
            "Requests identity scopes only (`openid email profile`) — never the calendar. "
            "Returns a JSON `authorization_url` for the caller to redirect to. Contrast with "
            "`/api/auth/login/microsoft`, which connects a calendar to an existing session."
        ),
        "parameters": [_RETURN_TO],
        "responses": {
            "200": {"description": "`{\"authorization_url\": \"...\"}`"},
            "400": {"description": "`invalid_return_to`."},
            "503": {"description": "`oauth_not_configured`."},
        },
    },
    ("/api/auth/login/microsoft", "get"): {
        "description": (
            "Starts connecting the **signed-in** user's Outlook calendar. This is not a "
            "sign-in endpoint: it requires an existing session and returns a JSON "
            "`authorization_url` for the caller to redirect to. For sign-in, use "
            "`/api/auth/signin/microsoft`."
        ),
        "parameters": [_RETURN_TO],
        "responses": {
            "200": {"description": "`{\"authorization_url\": \"https://login.microsoftonline.com/...\"}`"},
            "503": {"description": "`oauth_not_configured` — Microsoft credentials are absent."},
        },
    },
    ("/api/google/oauth/callback", "get"): {"parameters": _OAUTH_CALLBACK_PARAMS},
    ("/api/microsoft/oauth/callback", "get"): {"parameters": _OAUTH_CALLBACK_PARAMS},

    # --- audit ---
    ("/api/audit/logs", "get"): {
        "parameters": [
            _q(
                "limit",
                {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
                "Clamped to 1..200. Unparseable values fall back to 50.",
            )
        ],
    },

    # --- activity (Epic E5 — distinct from the audit trail above) ---
    ("/api/activity", "get"): {
        "description": "Product-facing feed of approved writes and suggestion "
                       "accept/complete outcomes. Distinct from `/api/audit/logs` "
                       "(internal audit trail of every connector call).",
        "parameters": [
            _q(
                "limit",
                {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
                "Clamped to 1..200. Unparseable values fall back to 50.",
            )
        ],
    },

    # --- automation ---
    ("/api/automation/interpret", "post"): {
        "requestBody": _body(
            {"instruction": {"type": "string", "example": "email dana the Q3 numbers"}},
            ["instruction"],
        ),
    },
    ("/api/automation/collect", "post"): {
        "requestBody": _body(
            {
                "message": {"type": "string"},
                "state": {**_OBJ, "description": "Slot-filling state echoed from the prior turn."},
                "conversation_id": _OBJECT_ID,
            },
            ["message"],
        ),
    },
    ("/api/automation/collect/async", "post"): {
        "requestBody": _body(
            {
                "message": {"type": "string"},
                "state": {**_OBJ, "description": "Slot-filling state echoed from the prior turn."},
                "conversation_id": _OBJECT_ID,
                "attachment_ids": {"type": "array", "items": {"type": "string"}},
            },
            ["message"],
        ),
        "responses": {
            "202": {"description": "Job accepted: `{job_id, status}`. Poll `GET /api/jobs/{id}` "
                                   "or subscribe to `GET /api/jobs/{id}/stream`."},
        },
    },
    ("/api/jobs/{job_id}", "get"): {
        "responses": {
            "200": {"description": "Job status/progress/result/error."},
            "404": {"description": "No such job for this user."},
        },
    },
    ("/api/jobs/{job_id}", "delete"): {
        "responses": {
            "200": {"description": "`{cancelled, job_id, status}`. Cancellation is cooperative."},
            "404": {"description": "No such job for this user."},
        },
    },
    ("/api/jobs/{job_id}/stream", "get"): {
        "responses": {
            "200": {"description": "text/event-stream relaying the job's progress events."},
            "404": {"description": "No such job for this user."},
        },
    },
    ("/api/automation/chat/stream", "post"): {
        "requestBody": _body(
            {
                "message": {"type": "string"},
                "state": {**_OBJ, "description": "Slot-filling state echoed from the prior turn."},
                "conversation_id": _OBJECT_ID,
                "attachment_ids": {"type": "array", "items": {"type": "string"}},
            },
            ["message"],
        ),
    },
    ("/api/automation/execute", "post"): {
        "requestBody": _body(
            {
                "tool": {"type": "string", "example": "gmail.send_email"},
                "params": _OBJ,
                "confirmed": {
                    "type": "boolean",
                    "default": False,
                    "description": "Must be true for tools that require confirmation.",
                },
                "state": _OBJ,
            },
            ["tool"],
        ),
    },
    ("/api/automation/approve", "post"): {
        "requestBody": _body({"tool": {"type": "string"}, "params": _OBJ, "state": _OBJ}, ["tool"]),
    },
    ("/api/automation/orchestrate", "post"): {
        "requestBody": _body(
            {
                "message": {"type": "string", "example": "Schedule a meeting tomorrow at 4pm with "
                                                           "John, create a Teams meeting, and email him the agenda."},
                "conversation_id": _OBJECT_ID,
            },
            ["message"],
        ),
    },
    ("/api/automation/orchestrate/{run_id}/confirm", "post"): {
        "requestBody": _body(
            {
                "task_id": {"type": "string"},
                "approve": {"type": "boolean", "default": False},
            },
            ["task_id"],
        ),
    },
    ("/api/automation/orchestrate/{run_id}/provide", "post"): {
        "requestBody": _body(
            {
                "task_id": {"type": "string"},
                "answer": {"type": "string", "example": "sara@acme.com"},
            },
            ["task_id", "answer"],
        ),
    },
    ("/api/automation/workflows", "post"): {
        "requestBody": _body(
            {
                "name": {"type": "string"},
                "natural_language_goal": {"type": "string"},
                "trigger_type": {"type": "string", "default": "manual"},
                "trigger_config": _OBJ,
                "action_config": _OBJ,
                "enabled": {"type": "boolean", "default": False},
            },
            ["name"],
        ),
        "responses": {"201": {"description": "Workflow created."}},
    },
    ("/api/automation/workflows/{workflow_id}", "patch"): {
        "requestBody": _body(
            {
                "name": {"type": "string"},
                "natural_language_goal": {"type": "string"},
                "trigger_type": {"type": "string"},
                "trigger_config": _OBJ,
                "action_config": _OBJ,
                "enabled": {"type": "boolean"},
            }
        ),
    },

    # --- calendar ---
    ("/api/calendar/events", "get"): {
        "parameters": [
            _q("start", {"type": "string", "format": "date-time"}, "ISO 8601. Defaults to now."),
            _q("end", {"type": "string", "format": "date-time"}, "ISO 8601. Defaults to now + 7 days."),
        ],
    },
    # --- daily brief (Epic E3) ---
    ("/api/brief", "get"): {
        "description": "Full Daily Brief: greeting, calendar, tasks, reminders, read-only "
                       "important email, weather, travel, a summary, suggestions, and a "
                       "single AI-ranked `topSuggestion` (Epic E4, additive — null when no "
                       "rule fires). Every section degrades gracefully; always 200 with a "
                       "complete JSON envelope.",
        "parameters": [
            _q("date", {"type": "string", "format": "date"},
               "Target day (`YYYY-MM-DD`). Defaults to today in the user's timezone. "
               "Weather/travel are populated for today only."),
        ],
    },
    ("/api/brief/daily", "get"): {
        "description": "Events-only brief (US-E3-API-1) plus weather/travel/greeting for today.",
        "parameters": [
            _q("date", {"type": "string", "format": "date"},
               "Target day (`YYYY-MM-DD`). Defaults to today in the user's timezone."),
        ],
    },
    ("/api/calendar/ios-sync", "post"): {
        "description": "Full-replace: prior device-synced rows are soft-deleted, then the batch is inserted.",
        "requestBody": _body(
            {
                "events": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["title", "start_time", "end_time"],
                        "properties": {
                            "title": {"type": "string"},
                            "start_time": {"type": "string", "format": "date-time"},
                            "end_time": {"type": "string", "format": "date-time"},
                            "location": {"type": "string"},
                        },
                    },
                }
            },
            ["events"],
        ),
    },

    # --- chat ---
    ("/api/chat/attachments", "post"): {
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["file"],
                        "properties": {
                            "file": {
                                "type": "string",
                                "format": "binary",
                                "description": "PDF, JPEG, or PNG.",
                            },
                            "conversation_id": _OBJECT_ID,
                        },
                    }
                }
            },
        },
        "responses": {
            "400": {"description": "`no_file` or `unsupported_file_type`."},
            "413": {"description": "`file_too_large`."},
        },
    },
    ("/api/chat/conversations", "post"): {
        "requestBody": _body({"title": {"type": "string", "maxLength": 200}}),
        "responses": {"201": {"description": "Conversation created."}},
    },
    ("/api/chat/memory", "post"): {
        "requestBody": _body(
            {"category": {"type": "string", "maxLength": 50}, "content": {"type": "string"}},
            ["category", "content"],
        ),
        "responses": {"201": {"description": "Memory created."}},
    },
    ("/api/chat/memory/{memory_id}", "patch"): {
        "requestBody": _body({"category": {"type": "string", "maxLength": 50}, "content": {"type": "string"}}),
    },
    ("/api/chat/conversations", "get"): {
        "parameters": [
            _q("limit", {"type": "integer", "minimum": 1, "maximum": 100, "default": 50}),
            _q("offset", {"type": "integer", "minimum": 0, "maximum": 100000, "default": 0}),
        ],
    },
    ("/api/chat/conversations/{conversation_id}/messages", "get"): {
        "parameters": [
            _q("limit", {"type": "integer", "minimum": 1, "maximum": 500, "default": 200}),
            _q("offset", {"type": "integer", "minimum": 0, "maximum": 1000000, "default": 0}),
        ],
    },
    ("/api/chat/conversations/{conversation_id}/messages", "post"): {
        "requestBody": _body(
            {
                "role": {"type": "string", "enum": CHAT_ROLES},
                "text": {"type": "string"},
                "result": {**_OBJ, "description": "Structured tool result, for assistant turns."},
                "kind": {"type": "string"},
                "tool": {"type": "string"},
                "attachment_ids": {"type": "array", "items": _OBJECT_ID},
            },
            ["role"],
        ),
        "responses": {
            "400": {
                "description": (
                    "`bad_request` — `role` is not `user`/`assistant`, or `result` is not an object."
                )
            },
            "404": {"description": "`not_found` — conversation missing, or owned by another user."},
        },
    },

    # --- connections ---
    ("/api/connections/{service}/connect", "post"): {
        "requestBody": _body({"return_to": {"type": "string"}}),
        "responses": {
            "200": {"description": "`{\"authorization_url\": \"...\"}` for incremental consent."},
            "404": {"description": "`unknown_service`."},
        },
    },
    ("/api/connections/{service}/disconnect", "post"): {
        "responses": {"404": {"description": "`unknown_service`."}},
    },
    ("/api/connections/{service}/capabilities", "get"): {
        "responses": {"404": {"description": "`unknown_service`."}},
    },

    # --- maps ---
    ("/api/maps/search", "post"): {
        "requestBody": _body(
            {
                "query": {"type": "string", "example": "coffee near Shoreditch"},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
                "place_id": {"type": "string", "description": "Fetch one place instead of searching."},
            },
            ["query"],
        ),
    },
    ("/api/maps/directions", "post"): {
        "requestBody": _body(
            {
                "origin": {"type": "string"},
                "destination": {"type": "string"},
                "travel_mode": {"type": "string", "enum": TRAVEL_MODES, "default": "DRIVE"},
            },
            ["origin", "destination"],
        ),
    },
    ("/api/maps/distance-matrix", "post"): {
        "requestBody": _body(
            {
                "origins": {"type": "array", "items": _STR},
                "destinations": {"type": "array", "items": _STR},
                "travel_mode": {"type": "string", "enum": TRAVEL_MODES, "default": "DRIVE"},
            },
            ["origins", "destinations"],
        ),
    },
    ("/api/maps/static-map", "get"): {
        "description": "Proxies Google Static Maps so `GOOGLE_MAPS_API_KEY` never reaches the browser.",
        "parameters": [
            _q("size", {"type": "string", "default": "640x400"}, "WIDTHxHEIGHT in pixels."),
            _q("scale", {"type": "string", "default": "2"}),
            _q("polyline", _STR, "Encoded polyline; drawn as the route path."),
            _q("markers", {"type": "array", "items": _STR}, "Repeatable."),
            _q("center", _STR, "`lat,lng` or a place name."),
            _q("zoom", _STR),
        ],
        "responses": {
            "200": {"description": "PNG image.", "content": {"image/png": {"schema": {"type": "string", "format": "binary"}}}},
            "502": {"description": "`static_map_failed` — upstream Google error."},
        },
    },
    # --- profile ---
    ("/api/profile", "put"): {
        "description": "Upsert the household profile. `display_name` is required; other fields "
                       "are applied when present. An invalid payload is rejected wholesale (400) "
                       "with a `details` map — never a partial save.",
        "requestBody": _body(
            {
                "display_name": {"type": "string", "maxLength": 255},
                "partner_name": {"type": "string", "maxLength": 255, "description": "Send \"\" to clear."},
                "country_code": {"type": "string", "description": "ISO 3166-1 alpha-2 (e.g. `GB`). Defaults to GB."},
                "postcode": {"type": "string", "maxLength": 16, "description": "Loosely validated per country."},
                "locale": {"type": "string", "description": "e.g. `en-GB`. Defaults to en-GB."},
            },
            ["display_name"],
        ),
        "responses": {
            "200": {"description": "Profile saved; returns the full profile with `exists: true`."},
            "400": {"description": "`validation_error` with a `details` map of field errors."},
        },
    },
    ("/api/profile/erasure", "delete"): {
        "description": "GDPR / CAT 12 account erasure. A verified request: re-confirm your "
                       "identity. Password accounts send their password in `password`; "
                       "OAuth-only accounts (no password) send their own account email in "
                       "`confirm_email` (matched case-insensitively). Hard-deletes all "
                       "household data (profile, family members — including children's records "
                       "— and future user-owned collections), writes a single non-personal audit "
                       "record, and invalidates every active session (the current token 401s on "
                       "its next request). The User login record itself is retained (out of scope).",
        "requestBody": _body(
            {
                "password": {"type": "string",
                             "description": "Password accounts: your account password, re-entered."},
                "confirm_email": {"type": "string",
                                  "description": "OAuth-only accounts: your account email, re-typed."},
            },
        ),
        "responses": {
            "200": {"description": "`{success: true, message: \"Account data erased successfully.\"}`."},
            "403": {"description": "`{error: \"Password verification failed.\"}` (password accounts) "
                                   "or `{error: \"Email confirmation failed.\"}` (OAuth-only accounts)."},
        },
    },

    # --- family_members ---
    ("/api/family-members", "post"): {
        "requestBody": _body(
            {
                "name": {"type": "string", "maxLength": 255},
                "relationship": {"type": "string", "maxLength": 50, "default": "child"},
                "date_of_birth": {"type": "string", "format": "date", "description": "ISO `YYYY-MM-DD`, not in the future."},
                "school": {"type": "string", "maxLength": 255},
            },
            ["name"],
        ),
        "responses": {
            "201": {"description": "Family member created."},
            "400": {"description": "`validation_error` with a `details` map of field errors."},
        },
    },
    ("/api/family-members/{member_id}", "patch"): {
        "requestBody": _body(
            {
                "name": {"type": "string", "maxLength": 255},
                "relationship": {"type": "string", "maxLength": 50},
                "date_of_birth": {"type": "string", "format": "date"},
                "school": {"type": "string", "maxLength": 255},
            }
        ),
        "responses": {"404": {"description": "`not_found` — unknown or owned by another user."}},
    },
    ("/api/family-members/{member_id}", "delete"): {
        "responses": {
            "200": {"description": "`{deleted: true, id}`. Soft delete (stamps `deleted_at`)."},
            "404": {"description": "`not_found` — unknown, already deleted, or owned by another user."},
        },
    },

    # --- term dates (Epic E8: extract from an upload, then confirm-to-save) ---
    ("/api/term-dates/extract", "post"): {
        "requestBody": _body(
            {
                "attachment_id": {"type": "string",
                                  "description": "Id from `POST /api/chat/attachments`."},
            },
            ["attachment_id"],
        ),
        "responses": {
            "200": {"description": "Candidate term dates, the caller's children, and "
                                   "ambiguity flags. Persists nothing (confirm step follows)."},
            "400": {"description": "`validation_error` — 'attachment_id' is required."},
            "404": {"description": "`not_found` — unknown, or not the caller's, attachment."},
        },
    },
    ("/api/term-dates/confirm", "post"): {
        "requestBody": _body(
            {
                "family_member_id": {"type": "string"},
                "term_dates": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "label": {"type": "string", "maxLength": 255},
                            "start_date": {"type": "string", "format": "date"},
                            "end_date": {"type": "string", "format": "date"},
                        },
                    },
                },
            },
            ["family_member_id", "term_dates"],
        ),
        "responses": {
            "200": {"description": "Confirmed term dates saved onto the family member."},
            "400": {"description": "`validation_error` with a `details` map of field errors."},
            "404": {"description": "`not_found` — member unknown or not the caller's."},
        },
    },

    ("/api/location/ping", "post"): {
        "requestBody": _body(
            {
                "lat": {"type": "number", "minimum": -90, "maximum": 90},
                "lng": {"type": "number", "minimum": -180, "maximum": 180},
                "accuracy": {"type": "number", "description": "GPS accuracy radius in metres."},
                "timezone": {"type": "string", "description": "IANA tz, e.g. `Europe/London`."},
                "captured_at": {"type": "string", "description": "ISO 8601 time the device took the fix."},
            },
            ["lat", "lng"],
        ),
        "responses": {
            "200": {"description": "Location stored; returns the latest fix."},
            "400": {"description": "`invalid_location` — coordinates missing or out of range."},
        },
    },

    ("/api/weather", "get"): {
        "parameters": [
            _q("location", {"type": "string"}, "City name or 'lat,lng'.", required=True),
            _q("forecast", {"type": "boolean"}, "Return a multi-day forecast instead of current."),
            _q("days", {"type": "integer"}, "Forecast days (<=10); used with forecast=1."),
        ],
        "responses": {
            "200": {"description": "Weather JSON — current conditions, or a forecast."},
            "400": {"description": "`bad_request` — 'location' is required."},
            "502": {"description": "`upstream_service_error` — provider error (e.g. Weather API not enabled for the key)."},
            "503": {"description": "`maps_not_configured` — GOOGLE_MAPS_API_KEY is unset."},
        },
    },

    # --- voice (STT/TTS; pluggable provider, stub by default) ---
    ("/api/voice/transcribe", "post"): {
        "requestBody": _body(
            {
                "audio_base64": {"type": "string", "format": "byte",
                                 "description": "Base64-encoded audio bytes."},
                "encoding": {"type": "string",
                             "enum": ["LINEAR16", "FLAC", "MULAW", "OGG_OPUS", "AMR", "AMR_WB", "WEBM_OPUS"],
                             "description": "Audio encoding of the decoded bytes."},
                "sample_rate_hz": {"type": "integer", "minimum": 1,
                                   "description": "Sample rate in Hz (positive integer)."},
            },
            ["audio_base64", "encoding", "sample_rate_hz"],
        ),
        "responses": {
            "200": {"description": "`{text}` — transcript; empty string for silent/unrecognizable audio."},
            "400": {"description": "`validation_error` — missing/invalid body, base64, encoding, or sample rate."},
            "413": {"description": "`payload_too_large` — decoded audio exceeds VOICE_MAX_AUDIO_BYTES."},
            "502": {"description": "`voice_upstream_error` — the active provider failed."},
            "503": {"description": "`voice_unavailable` — provider not configured/available (e.g. Google creds missing)."},
            "504": {"description": "`voice_timeout` — the provider timed out."},
        },
    },
    ("/api/voice/synthesize", "post"): {
        "requestBody": _body(
            {"text": {"type": "string", "minLength": 1, "maxLength": 5000,
                      "description": "Text to synthesize (1..VOICE_MAX_TEXT_CHARS chars)."}},
            ["text"],
        ),
        "responses": {
            "200": {"description": "`{audio_base64, mime_type}` — synthesized audio (default `audio/mpeg`)."},
            "400": {"description": "`validation_error` — missing/empty text or over the length limit."},
            "502": {"description": "`voice_upstream_error` — the active provider failed."},
            "503": {"description": "`voice_unavailable` — provider not configured/available."},
            "504": {"description": "`voice_timeout` — the provider timed out."},
        },
    },

    # --- billing (Stripe + day-7 paywall; Epic E7) ---
    ("/api/billing/status", "get"): {
        "description": "Day-7 paywall status for the signed-in user. Both flags default "
                       "OFF, so `nudge_due`/`hard_blocked` are `false` for everyone until "
                       "enabled. An active/trialing subscription is never gated.",
        "responses": {
            "200": {"description": "`{day, nudge_due, hard_blocked, subscription_status}`."},
        },
    },
    ("/api/billing/checkout", "post"): {
        "description": "Create a Stripe Checkout Session. Send a client-generated "
                       "`Idempotency-Key` header — a replayed key returns the same session "
                       "(no duplicate). Requires no request body.",
        "parameters": [
            {"name": "Idempotency-Key", "in": "header", "required": True, "schema": _STR,
             "description": "Client-generated idempotency key. A replay returns the same session."},
        ],
        "responses": {
            "200": {"description": "`{checkout_url, session_id}`."},
            "400": {"description": "`missing_idempotency_key` — header absent, with a `request_id`."},
            "502": {"description": "`stripe_upstream_error` — Stripe reachable but the call failed."},
            "503": {"description": "`stripe_not_configured` — no Stripe credentials (never a fabricated URL)."},
        },
    },
    ("/api/billing/webhook", "post"): {
        "description": "Stripe webhook receiver. **Unauthenticated by design** — verified by "
                       "the `Stripe-Signature` header, not a session. Idempotent: a replayed "
                       "event id is a 200 no-op (Stripe delivers at-least-once).",
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": {"type": "object", "additionalProperties": True,
                        "description": "Raw Stripe event JSON (verified by signature)."}}},
        },
        "responses": {
            "200": {"description": "`{received: true, duplicate: bool}`."},
            "400": {"description": "`invalid_signature` — bad/missing `Stripe-Signature`."},
            "503": {"description": "`stripe_not_configured` — no webhook secret configured."},
        },
    },

    # --- push (device registry; Epic E7) ---
    ("/api/push/register", "post"): {
        "description": "Register (or update) the signed-in user's device push token. Idempotent "
                       "by `(user, push_token)` — a repeat call updates the row and revives a "
                       "previously unregistered one. The stored token is never echoed back.",
        "requestBody": _body(
            {
                "push_token": {"type": "string", "description": "The device push token (e.g. an "
                               "Expo/FCM/APNs token). Never returned in any response."},
                "platform": {"type": "string", "enum": ["ios", "android"]},
                "timezone_offset_minutes": {
                    "type": "integer",
                    "description": "Minutes to ADD to UTC for device-local time (east-positive), "
                                   "e.g. -300 = America/New_York (EST). Drives quiet hours + the cap.",
                },
            },
            ["push_token", "platform", "timezone_offset_minutes"],
        ),
        "responses": {
            "200": {"description": "`{id, platform, enabled, timezone_offset_minutes, created_at, updated_at}`."},
            "400": {"description": "`invalid_platform` / `invalid_push_token` / `invalid_timezone` / "
                                   "`validation_error`, each with a `request_id`."},
        },
    },
    ("/api/push/unregister", "post"): {
        "description": "Soft-delete the signed-in user's device push token. Idempotent and "
                       "non-leaky: always 200 `{unregistered: true}`, whether or not a row matched.",
        "requestBody": _body(
            {"push_token": {"type": "string", "description": "The device push token to remove."}},
            ["push_token"],
        ),
        "responses": {"200": {"description": "`{unregistered: true}`."}},
    },

    ("/api/suggestions/generate", "post"): {
        "responses": {"200": {"description": "`{suggestion: {...} | null}` — runs the engine now; null if nothing fired."}},
    },
    ("/api/suggestions", "get"): {
        "parameters": [
            _q("status", {"type": "string"}, "Filter to one lifecycle status (e.g. `generated`, `dismissed`)."),
            _q("include_archived", {"type": "boolean"}, "Include archived suggestions (excluded by default)."),
        ],
        "responses": {"200": {"description": "This user's suggestions, newest first. Resurfaces due-snoozed ones."}},
    },
    ("/api/suggestions/{suggestion_id}/snooze", "post"): {
        "requestBody": _body(
            {"until": {"type": "string", "format": "date-time", "description": "ISO-8601, must be in the future."}},
            ["until"],
        ),
        "responses": {
            "200": {"description": "Suggestion snoozed."},
            "400": {"description": "`bad_request` — 'until' missing, malformed, or not in the future."},
            "404": {"description": "`not_found` — unknown or owned by another user."},
            "409": {"description": "`invalid_transition` — current status can't move to snoozed."},
        },
    },
    ("/api/suggestions/{suggestion_id}/view", "post"): {
        "responses": {
            "200": {"description": "Suggestion marked viewed."},
            "404": {"description": "`not_found` — unknown or owned by another user."},
            "409": {"description": "`invalid_transition` — current status can't move to viewed."},
        },
    },
    ("/api/suggestions/{suggestion_id}/accept", "post"): {
        "responses": {
            "200": {"description": "Suggestion accepted."},
            "404": {"description": "`not_found` — unknown or owned by another user."},
            "409": {"description": "`invalid_transition` — current status can't move to accepted."},
        },
    },
    ("/api/suggestions/{suggestion_id}/complete", "post"): {
        "responses": {
            "200": {"description": "Suggestion marked completed (records an Epic E5 activity log entry)."},
            "404": {"description": "`not_found` — unknown or owned by another user."},
            "409": {"description": "`invalid_transition` — current status can't move to completed."},
        },
    },
    ("/api/suggestions/{suggestion_id}/dismiss", "post"): {
        "responses": {
            "200": {"description": "Suggestion dismissed."},
            "404": {"description": "`not_found` — unknown or owned by another user."},
            "409": {"description": "`invalid_transition` — current status can't move to dismissed."},
        },
    },
    ("/api/suggestions/{suggestion_id}/expire", "post"): {
        "responses": {
            "200": {"description": "Suggestion force-expired."},
            "404": {"description": "`not_found` — unknown or owned by another user."},
            "409": {"description": "`invalid_transition` — current status can't move to expired."},
        },
    },
    ("/api/suggestions/{suggestion_id}/archive", "post"): {
        "responses": {
            "200": {"description": "Suggestion archived (hidden from the default list; works from any status)."},
            "404": {"description": "`not_found` — unknown or owned by another user."},
        },
    },
}


def _openapi_path(rule) -> str:
    return _PARAM_RE.sub(r"{\1}", str(rule))


def _tag_for(endpoint: str) -> str:
    return endpoint.split(".")[0] if "." in endpoint else "system"


def _summary(view) -> str:
    doc = (view.__doc__ or "").strip()
    return doc.splitlines()[0] if doc else ""


def build_spec() -> dict:
    app = current_app
    paths: dict[str, dict] = {}
    used_tags: set[str] = set()

    for rule in app.url_map.iter_rules():
        if rule.endpoint == "static":
            continue
        methods = sorted(rule.methods - {"HEAD", "OPTIONS"})
        if not methods:
            continue

        view = app.view_functions[rule.endpoint]
        secured = getattr(view, "__login_required__", False)
        path = _openapi_path(rule)
        tag = _tag_for(rule.endpoint)
        used_tags.add(tag)

        path_params = [
            {
                "name": arg,
                "in": "path",
                "required": True,
                "schema": _PATH_PARAM_SCHEMAS.get(arg, {"type": "string"}),
            }
            for arg in sorted(rule.arguments)
        ]

        for method in methods:
            operation: dict = {
                "operationId": f"{rule.endpoint}_{method.lower()}",
                "tags": [tag],
                "summary": _summary(view),
                "responses": {"200": {"description": "Success"}},
            }
            if path_params:
                operation["parameters"] = list(path_params)
            if secured:
                operation["security"] = [{"bearerAuth": []}, {"cookieAuth": []}]
                operation["responses"]["401"] = {
                    "description": "Missing or invalid session.",
                    "content": {"application/json": {"schema": _ERROR_SCHEMA}},
                }

            override = _OVERLAY.get((path, method.lower()))
            if override:
                # Never mutate _OVERLAY: it is module-level and reused per request.
                operation["responses"] = {
                    **operation["responses"],
                    **override.get("responses", {}),
                }
                for key, value in override.items():
                    if key == "responses":
                        continue
                    if key == "parameters":
                        # Query params are declared by hand; path params are derived.
                        operation["parameters"] = path_params + list(value)
                    else:
                        operation[key] = value

            paths.setdefault(path, {})[method.lower()] = operation

    return {
        "openapi": "3.1.0",
        "info": {
            "title": "Google Automation Hub API",
            "version": "1.0.0",
            "description": (
                "Authenticate via `POST /api/auth/register` or `POST /api/auth/login`, then "
                "click **Authorize** and paste the returned JWT. Browser clients receive the "
                "same JWT as an httpOnly cookie."
            ),
        },
        "servers": [{"url": "/"}],
        "tags": [{"name": t, "description": _TAG_DESCRIPTIONS.get(t, "")} for t in sorted(used_tags)],
        "components": {
            "securitySchemes": {
                "bearerAuth": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"},
                "cookieAuth": {
                    "type": "apiKey",
                    "in": "cookie",
                    "name": app.config["SESSION_COOKIE_NAME"],
                },
            },
            "schemas": {"Error": _ERROR_SCHEMA},
        },
        "paths": paths,
    }


_SWAGGER_HTML = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>Automation Hub API</title>
    <link rel="stylesheet" href="https://unpkg.com/swagger-ui-dist@5.17.14/swagger-ui.css" />
  </head>
  <body>
    <div id="swagger-ui"></div>
    <script src="https://unpkg.com/swagger-ui-dist@5.17.14/swagger-ui-bundle.js" crossorigin></script>
    <script>
      window.ui = SwaggerUIBundle({
        url: "{{ spec_url }}",
        dom_id: "#swagger-ui",
        persistAuthorization: true,
        deepLinking: true,
        tryItOutEnabled: true,
      });
    </script>
  </body>
</html>
"""


@docs_bp.get("/openapi.json")
def openapi_json():
    """Machine-readable OpenAPI 3.1 description of every registered route."""
    return jsonify(build_spec())


@docs_bp.get("/docs")
def swagger_ui():
    """Interactive Swagger UI for exploring and calling the API."""
    return render_template_string(_SWAGGER_HTML, spec_url="/api/openapi.json")


@docs_bp.get("/swagger")
def swagger_alias():
    """Alias of ``/api/docs`` — the friendlier ``/api/swagger`` name. Same
    auto-discovered spec, same interactive UI."""
    return render_template_string(_SWAGGER_HTML, spec_url="/api/openapi.json")


@docs_bp.get("/developer/routes")
def developer_routes():
    """Developer-only: every route currently registered by the app.

    A flat, dynamically-derived list (``method`` + ``path``, plus the Flask
    endpoint and whether it needs auth) — the ground truth for "what is actually
    mounted", useful for spotting a route that's implemented but undocumented.
    Reads ``app.url_map`` at request time, so it never drifts. Gated by
    ``ENABLE_API_DOCS`` (this whole blueprint is)."""
    app = current_app
    routes = []
    for rule in app.url_map.iter_rules():
        if rule.endpoint == "static":
            continue
        methods = sorted(rule.methods - {"HEAD", "OPTIONS"})
        view = app.view_functions.get(rule.endpoint)
        secured = bool(getattr(view, "__login_required__", False))
        for method in methods:
            routes.append({
                "method": method,
                "path": _openapi_path(rule),
                "endpoint": rule.endpoint,
                "auth": secured,
            })
    routes.sort(key=lambda r: (r["path"], r["method"]))
    return jsonify({"count": len(routes), "routes": routes})
