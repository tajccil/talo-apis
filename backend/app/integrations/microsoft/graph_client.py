"""Shared Microsoft Graph HTTP client for connectors.

Centralises what every Graph-backed connector needs -- the delegated access
token, one shared circuit breaker, a request timeout, and error translation --
so a new service (Contacts, To Do, OneNote, Teams) is just its endpoints plus
response normalisation.

Error contract:
- No stored token / no access token -> ``NotConnectedError`` (reconnect).
- Timeout / connection failure / open circuit -> ``UpstreamServiceError``
  (friendly "try again"); network failures trip the shared breaker.
- HTTP 4xx/5xx are left as ``requests.HTTPError`` and propagate to
  ``BaseConnector._run_handler``, which surfaces Graph's own error message.
  ``raise_for_status`` runs OUTSIDE the breaker so a 404 never opens the circuit.
"""
from __future__ import annotations

import requests

from app.integrations.core import token_manager
from app.integrations.core.circuit_breaker import CircuitBreaker, CircuitOpenError
from app.integrations.core.permission_policy import NotConnectedError, UpstreamServiceError

GRAPH_BASE = "https://graph.microsoft.com/v1.0"
GRAPH_TIMEOUT_SECONDS = 10

# One breaker for all Graph traffic from the newer connectors (per process).
_breaker = CircuitBreaker(fail_max=3, reset_timeout=30.0, name="microsoft-graph-client")


class GraphClient:
    """Thin delegated-auth wrapper over Microsoft Graph for one connected account."""

    def __init__(self, account, service_key: str):
        self.account = account
        self.service_key = service_key

    def _token(self) -> str:
        if not self.account or not self.account.encrypted_refresh_token:
            raise NotConnectedError(
                "No Microsoft refresh token stored; reconnect required.",
                provider="microsoft", service=self.service_key,
            )
        token = token_manager.get_access_token(self.account)
        if not token:
            raise NotConnectedError(
                "Microsoft did not return an access token; reconnect required.",
                provider="microsoft", service=self.service_key,
            )
        return token

    def request(self, method: str, path: str, *, params=None, json=None,
                data=None, headers=None) -> dict:
        url = path if path.startswith("http") else f"{GRAPH_BASE}{path}"
        req_headers = {"Authorization": f"Bearer {self._token()}"}
        if headers:
            req_headers.update(headers)
        try:
            resp = _breaker.call(
                requests.request, method, url,
                headers=req_headers, params=params, json=json, data=data,
                timeout=GRAPH_TIMEOUT_SECONDS,
            )
        except CircuitOpenError as exc:
            raise UpstreamServiceError(
                "Microsoft Graph is temporarily unavailable. Please try again shortly.",
                provider="microsoft", service=self.service_key,
            ) from exc
        except requests.exceptions.Timeout as exc:
            raise UpstreamServiceError(
                "Microsoft Graph timed out. Please try again.",
                provider="microsoft", service=self.service_key,
            ) from exc
        except requests.RequestException as exc:
            raise UpstreamServiceError(
                "Microsoft Graph request failed. Please try again.",
                provider="microsoft", service=self.service_key,
            ) from exc
        # Outside the breaker: a 4xx/5xx is the app's/user's problem, not an
        # outage, and must not count toward opening the circuit.
        resp.raise_for_status()
        if resp.status_code == 204 or not resp.content:
            return {}
        return resp.json()

    def get(self, path: str, **kw) -> dict:
        return self.request("GET", path, **kw)

    def post(self, path: str, **kw) -> dict:
        return self.request("POST", path, **kw)

    def patch(self, path: str, **kw) -> dict:
        return self.request("PATCH", path, **kw)

    def delete(self, path: str, **kw) -> dict:
        return self.request("DELETE", path, **kw)


def clamp_top(value, default: int = 10, ceiling: int = 50) -> int:
    """Graph ``$top`` guard shared by list endpoints: 1 <= n <= ceiling."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = default
    return max(1, min(n, ceiling))
