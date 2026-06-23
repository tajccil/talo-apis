"""Audit logging with redaction.

Every connector action (read or write, previewed or executed) is recorded with
already-redacted summaries: no tokens, secrets, authorization headers, or raw
email bodies ever reach the database or logs.
"""
from __future__ import annotations

import json
import re

from app.extensions import db
from app.models import AuditLog

MAX_SUMMARY_LEN = 2000

# Keys whose values must never be stored.
_SENSITIVE_KEYS = {
    "token",
    "access_token",
    "refresh_token",
    "id_token",
    "client_secret",
    "authorization",
    "password",
    "api_key",
    "apikey",
    "encryption_key",
    "code_verifier",
    "raw",
    "body",
    "payload_raw",
}

# Value patterns that look like secrets.
_PATTERNS = [
    re.compile(r"ya29\.[0-9A-Za-z._\-]+"),          # Google access tokens
    re.compile(r"1//[0-9A-Za-z._\-]+"),             # Google refresh tokens
    re.compile(r"AIza[0-9A-Za-z._\-]{20,}"),        # Google API keys
    re.compile(r"(?i)bearer\s+[0-9A-Za-z._\-]+"),   # bearer tokens
]


def _redact_str(value: str) -> str:
    for pattern in _PATTERNS:
        value = pattern.sub("[REDACTED]", value)
    return value


def _redact(obj):
    if isinstance(obj, dict):
        out = {}
        for key, val in obj.items():
            if key.lower() in _SENSITIVE_KEYS:
                out[key] = "[REDACTED]"
            else:
                out[key] = _redact(val)
        return out
    if isinstance(obj, list):
        return [_redact(item) for item in obj]
    if isinstance(obj, str):
        return _redact_str(obj)
    return obj


def summarize(obj) -> str:
    if obj is None:
        return ""
    if isinstance(obj, str):
        text = _redact_str(obj)
    else:
        try:
            text = json.dumps(_redact(obj), default=str, ensure_ascii=False)
        except (TypeError, ValueError):
            text = _redact_str(str(obj))
    if len(text) > MAX_SUMMARY_LEN:
        text = text[:MAX_SUMMARY_LEN] + "...[truncated]"
    return text


def record(
    *,
    user_id,
    action_name: str,
    connector: str,
    request=None,
    result=None,
    confirmation_required: bool = False,
    confirmed_by_user: bool = False,
    commit: bool = True,
) -> AuditLog:
    entry = AuditLog(
        user_id=user_id,
        action_name=action_name,
        connector=connector,
        request_summary=summarize(request),
        result_summary=summarize(result),
        confirmation_required=confirmation_required,
        confirmed_by_user=confirmed_by_user,
    )
    db.session.add(entry)
    if commit:
        db.session.commit()
    return entry
