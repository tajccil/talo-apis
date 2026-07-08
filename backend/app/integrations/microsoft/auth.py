"""Microsoft Entra ID (Azure AD) OAuth 2.0 Authorization Code flow with PKCE.

Same security posture as the Google flow (``integrations/google/auth.py``):
- PKCE (S256) on every authorization request.
- ``state`` is a Fernet-encrypted, TTL-bounded JSON blob carrying the PKCE
  verifier server-side only — clients never see it, and it can't be forged
  (CSRF protection). The same encryption key as Google is reused.
- The client secret is only ever sent from the server to Microsoft's token
  endpoint; it never reaches the native app.

Blocked on Microsoft Entra credentials from Lucy (US-E1-API-3). This is a
credential/config blocker, not a code blocker — the flow targets the real,
public Microsoft endpoints and is exercised in tests with mocked HTTP.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
from urllib.parse import urlencode

import requests
from flask import current_app

from app.integrations.core import crypto

_AUTH_URI_TMPL = "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize"
_TOKEN_URI_TMPL = "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"

# Read-only calendar + the sign-in scopes needed for a refresh token.
DEFAULT_SCOPES = [
    "openid",
    "email",
    "profile",
    "offline_access",
    "https://graph.microsoft.com/Calendars.Read",
]

REQUIRED_CONFIG = (
    "MICROSOFT_OAUTH_CLIENT_ID",
    "MICROSOFT_OAUTH_CLIENT_SECRET",
    "MICROSOFT_OAUTH_REDIRECT_URI",
    "GOOGLE_TOKEN_ENCRYPTION_KEY",  # shared Fernet key used for state + tokens
)


def missing_config() -> list[str]:
    return [name for name in REQUIRED_CONFIG if not current_app.config.get(name)]


def _tenant() -> str:
    return current_app.config.get("MICROSOFT_TENANT_ID") or "common"


def _scopes() -> list[str]:
    return current_app.config.get("MICROSOFT_OAUTH_SCOPES") or DEFAULT_SCOPES


def _pkce_pair() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(os.urandom(64)).rstrip(b"=").decode("ascii")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def create_state(payload: dict) -> str:
    enriched = {**payload, "nonce": secrets.token_urlsafe(16), "ts": int(time.time())}
    return crypto.encrypt(json.dumps(enriched))


def read_state(state: str) -> dict:
    data = json.loads(crypto.decrypt(state))  # raises on forged/tampered state
    ttl = int(current_app.config.get("OAUTH_STATE_TTL_SECONDS", 600))
    if int(time.time()) - int(data.get("ts", 0)) > ttl:
        raise ValueError("OAuth state has expired; please start again.")
    return data


def build_authorization_url(*, user_id: str, return_to: str | None = None) -> tuple[str, str]:
    """Return (authorization_url, state) for a connect flow (PKCE S256)."""
    verifier, challenge = _pkce_pair()
    scopes = _scopes()
    state = create_state({
        "flow": "connect",
        "user_id": user_id,
        "scopes": scopes,
        "cv": verifier,
        "return_to": return_to,
    })
    params = {
        "client_id": current_app.config["MICROSOFT_OAUTH_CLIENT_ID"],
        "response_type": "code",
        "redirect_uri": current_app.config["MICROSOFT_OAUTH_REDIRECT_URI"],
        "response_mode": "query",
        "scope": " ".join(scopes),
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return f"{_AUTH_URI_TMPL.format(tenant=_tenant())}?{urlencode(params)}", state


def exchange_code(code: str, code_verifier: str) -> dict:
    resp = requests.post(
        _TOKEN_URI_TMPL.format(tenant=_tenant()),
        data={
            "client_id": current_app.config["MICROSOFT_OAUTH_CLIENT_ID"],
            "client_secret": current_app.config["MICROSOFT_OAUTH_CLIENT_SECRET"],
            "code": code,
            "code_verifier": code_verifier,
            "grant_type": "authorization_code",
            "redirect_uri": current_app.config["MICROSOFT_OAUTH_REDIRECT_URI"],
            "scope": " ".join(_scopes()),
        },
        timeout=20,
    )
    resp.raise_for_status()
    return resp.json()


def refresh_access_token(refresh_token: str) -> dict:
    resp = requests.post(
        _TOKEN_URI_TMPL.format(tenant=_tenant()),
        data={
            "client_id": current_app.config["MICROSOFT_OAUTH_CLIENT_ID"],
            "client_secret": current_app.config["MICROSOFT_OAUTH_CLIENT_SECRET"],
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
            "scope": " ".join(_scopes()),
        },
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()


def read_id_token_claims(id_token: str) -> dict:
    """Decode the id_token payload (no signature check).

    The token comes straight from Microsoft's token endpoint over TLS, so it is
    trusted here; we only read ``oid``/``email`` to key the connected account.
    """
    try:
        payload_b64 = id_token.split(".")[1]
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        return json.loads(base64.urlsafe_b64decode(padded))
    except Exception:
        return {}


def account_identity(tokens: dict) -> tuple[str | None, str | None]:
    """Return (provider_account_id, email) from the token response's id_token."""
    claims = read_id_token_claims(tokens.get("id_token") or "")
    account_id = claims.get("oid") or claims.get("sub")
    email = claims.get("email") or claims.get("preferred_username")
    return account_id, email


def granted_scope_list(token_response: dict) -> list[str]:
    return [s for s in (token_response.get("scope") or "").split(" ") if s]
