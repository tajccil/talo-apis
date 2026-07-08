"""Read-only Outlook calendar via Microsoft Graph (US-E1-API-3).

Exposes ``list_events(account, start, end)`` returning events in the SAME
unified shape the aggregator (US-E1-API-5) uses:
``{"id","title","start_time","end_time","location","provider":"microsoft"}``.

Every Graph call runs through a shared circuit breaker with a 10s timeout so a
slow/broken Graph never hangs a request or the whole aggregation.
"""
from __future__ import annotations

from datetime import datetime

import requests

from app.integrations.core import crypto
from app.integrations.core.circuit_breaker import CircuitBreaker, CircuitOpenError
from app.integrations.microsoft import auth as ms_auth
from app.integrations.core.permission_policy import NotConnectedError, UpstreamServiceError

_GRAPH_CALENDAR_VIEW = "https://graph.microsoft.com/v1.0/me/calendarView"
GRAPH_TIMEOUT_SECONDS = 10

# One breaker per process (US-E7-API-1 can reuse the class for its own upstream).
_breaker = CircuitBreaker(fail_max=3, reset_timeout=30.0, name="microsoft-graph")


def _iso(value) -> str:
    return value.isoformat() if isinstance(value, datetime) else str(value)


def _access_token(account) -> str:
    if not account.encrypted_refresh_token:
        raise NotConnectedError("No Microsoft refresh token stored; reconnect required.",
                                provider="microsoft", service="calendar")
    refresh_token = crypto.decrypt(account.encrypted_refresh_token)
    data = ms_auth.refresh_access_token(refresh_token)
    token = data.get("access_token")
    if not token:
        raise NotConnectedError("Microsoft did not return an access token; reconnect required.",
                                provider="microsoft", service="calendar")
    return token


def _fetch_calendar_view(access_token: str, start, end) -> list[dict]:
    try:
        resp = requests.get(
            _GRAPH_CALENDAR_VIEW,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Prefer": 'outlook.timezone="UTC"',
            },
            params={
                "startDateTime": _iso(start),
                "endDateTime": _iso(end),
                "$select": "id,subject,start,end,location",
                "$orderby": "start/dateTime",
                "$top": 100,
            },
            timeout=GRAPH_TIMEOUT_SECONDS,
        )
        resp.raise_for_status()
        return resp.json().get("value", [])
    except requests.exceptions.Timeout as exc:
        raise UpstreamServiceError(
            "Microsoft Graph timed out. Please try again.",
            provider="microsoft", service="calendar",
        ) from exc
    except requests.RequestException as exc:
        raise UpstreamServiceError(
            "Microsoft Graph request failed. Please try again.",
            provider="microsoft", service="calendar",
        ) from exc


def _normalize(event: dict) -> dict:
    start = event.get("start") or {}
    end = event.get("end") or {}
    location = event.get("location") or {}
    return {
        "id": event.get("id"),
        "title": event.get("subject"),
        "start_time": start.get("dateTime"),
        "end_time": end.get("dateTime"),
        "location": location.get("displayName"),
        "provider": "microsoft",
    }


def list_events(account, start, end) -> list[dict]:
    """Return the account's Outlook events in [start, end], read-only + normalized."""
    access_token = _access_token(account)
    try:
        raw = _breaker.call(_fetch_calendar_view, access_token, start, end)
    except CircuitOpenError as exc:
        raise UpstreamServiceError(
            "Microsoft Graph is temporarily unavailable. Please try again shortly.",
            provider="microsoft", service="calendar",
        ) from exc
    return [_normalize(e) for e in raw]
