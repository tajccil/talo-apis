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
from app.integrations.core.permission_policy import NotConnectedError

_AUTH_URI_TMPL = "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize"
_TOKEN_URI_TMPL = "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"

# Read/write calendar + the sign-in scopes needed for a refresh token. ReadWrite
# lets the connect path (and the dev harness's /login/microsoft) create/update/
# cancel events; it supersedes Read, so listing still works. Must match the
# outlook_calendar service scope in scope_registry.
DEFAULT_SCOPES = [
    "openid",
    "email",
    "profile",
    "offline_access",
    "https://graph.microsoft.com/Calendars.ReadWrite",
]

FLOW_SIGNIN = "signin"
FLOW_CONNECT = "connect"

# 'Continue with Microsoft' proves identity only. Calendar access is a separate,
# later consent -- see build_authorization_url.
SIGNIN_SCOPES = ["openid", "email", "profile"]

# Personal Microsoft accounts — do not set OAuth ``domain_hint`` for these.
_CONSUMER_EMAIL_DOMAINS = frozenset({
    "outlook.com",
    "hotmail.com",
    "live.com",
    "msn.com",
    "passport.com",
})


def normalize_email(raw: str | None) -> str:
    return (raw or "").strip().lower()


def domain_hint_for_email(login_hint: str | None) -> str | None:
    """Return Entra ``domain_hint`` for work/school emails (not personal MSA)."""
    if not login_hint or "@" not in login_hint:
        return None
    domain = login_hint.rsplit("@", 1)[-1].strip().lower()
    if not domain or domain in _CONSUMER_EMAIL_DOMAINS:
        return None
    return domain


def connect_identity_mismatch(
    user,
    *,
    account_id: str | None,
    email: str | None,
) -> str | None:
    """Return ``microsoft_account_mismatch`` when connect identity ≠ Talo MS user.

    Only enforced when the user already signed in with Microsoft (has
    ``microsoft_subject_id``). Google/password users may Link Outlook to a
    different mailbox on first connect.
    """
    ms_sub = getattr(user, "microsoft_subject_id", None)
    if not ms_sub:
        return None
    if account_id and account_id != ms_sub:
        return "microsoft_account_mismatch"

    user_email = normalize_email(getattr(user, "email", None))
    claim_email = normalize_email(email)
    if user_email and claim_email and user_email != claim_email:
        return "microsoft_account_mismatch"

    return None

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


def build_authorization_url(
    *,
    flow: str = FLOW_CONNECT,
    user_id: str | None = None,
    connect_scopes: list[str] | None = None,
    return_to: str | None = None,
    redirect_uri: str | None = None,
    service: str | None = None,
    login_hint: str | None = None,
    prompt: str | None = "select_account",
) -> tuple[str, str]:
    """Return (authorization_url, state) for a sign-in or connect flow (PKCE S256).

    Sign-in asks only for identity scopes: a user proving who they are should not
    also be handing over their mailbox. A connect flow requests exactly the
    service's scopes (``connect_scopes``) plus ``openid`` so the callback can
    identify the account -- Microsoft merges them into the one grant by
    incremental consent, so connecting Mail after Calendar keeps both.

    ``service`` is the scope_registry key (e.g. ``microsoft_teams``) so the
    callback can redirect with ``connected=<service>`` and verify the token
    actually includes that service's required scopes.

    ``login_hint`` + ``prompt=select_account`` steer Chrome Custom Tabs away from
    silently continuing with a different Microsoft account already signed in on
    the device (Talo JWT email is not visible to Entra without these params).
    """
    if flow == FLOW_CONNECT and not user_id:
        raise ValueError("A connect flow requires the user_id to attach the account to.")

    verifier, challenge = _pkce_pair()
    redirect_uri = redirect_uri or current_app.config["MICROSOFT_OAUTH_REDIRECT_URI"]
    if flow == FLOW_SIGNIN:
        scopes = list(SIGNIN_SCOPES)
    elif connect_scopes:
        # "openid" so the token response carries an id_token to key the account.
        scopes = sorted({"openid", *connect_scopes})
    else:
        scopes = _scopes()
    state = create_state({
        "flow": flow,
        "user_id": user_id,
        "service": service,
        "scopes": scopes,
        "cv": verifier,
        "return_to": return_to,
        "redirect_uri": redirect_uri,
    })
    params = {
        "client_id": current_app.config["MICROSOFT_OAUTH_CLIENT_ID"],
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "response_mode": "query",
        "scope": " ".join(scopes),
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    if login_hint:
        params["login_hint"] = login_hint
        domain_hint = domain_hint_for_email(login_hint)
        if domain_hint:
            params["domain_hint"] = domain_hint
    if prompt:
        params["prompt"] = prompt
    return f"{_AUTH_URI_TMPL.format(tenant=_tenant())}?{urlencode(params)}", state


def exchange_code(
    code: str,
    code_verifier: str,
    scopes: list[str] | None = None,
    redirect_uri: str | None = None,
) -> dict:
    """Redeem an authorization code.

    ``scopes`` must be the scopes the code was actually issued for -- they are
    carried in the OAuth state. Asking here for a superset (e.g. the connect
    scopes when redeeming a sign-in code) makes Microsoft reject the exchange.
    """
    resp = requests.post(
        _TOKEN_URI_TMPL.format(tenant=_tenant()),
        data={
            "client_id": current_app.config["MICROSOFT_OAUTH_CLIENT_ID"],
            "client_secret": current_app.config["MICROSOFT_OAUTH_CLIENT_SECRET"],
            "code": code,
            "code_verifier": code_verifier,
            "grant_type": "authorization_code",
            # Microsoft requires the exact redirect_uri used to obtain the code.
            "redirect_uri": redirect_uri or current_app.config["MICROSOFT_OAUTH_REDIRECT_URI"],
            "scope": " ".join(scopes or _scopes()),
        },
        timeout=20,
    )
    resp.raise_for_status()
    return resp.json()


def refresh_access_token(refresh_token: str) -> dict:
    """Exchange a refresh token for a fresh access token.

    Microsoft ROTATES refresh tokens: the response carries a new one and the
    presented token stops working. Callers must persist ``refresh_token`` from
    the result -- ``token_manager`` does. Discarding it breaks the connection as
    soon as the current access token expires.
    """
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
    # A user who revokes access from their Microsoft account page lands here.
    # That is a reconnect, not a 500.
    if resp.status_code == 400 and "invalid_grant" in resp.text:
        raise NotConnectedError(
            "Microsoft connection was revoked or expired; please reconnect.",
            provider="microsoft",
            service="calendar",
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


_GRAPH_RESOURCE = "https://graph.microsoft.com/"
_OIDC_SCOPES = {"openid", "profile", "email", "offline_access"}


def granted_scope_list(token_response: dict) -> list[str]:
    """Scopes actually granted, normalised to their fully-qualified form.

    Microsoft may echo a Graph permission back bare (``Calendars.Read``) rather
    than fully qualified. `scope_registry` stores the qualified form, so without
    this a successful connect would still read as "not connected".
    """
    granted = []
    for scope in (token_response.get("scope") or "").split(" "):
        if not scope:
            continue
        if scope in _OIDC_SCOPES or "://" in scope:
            granted.append(scope)
        else:
            granted.append(_GRAPH_RESOURCE + scope)
    return granted
