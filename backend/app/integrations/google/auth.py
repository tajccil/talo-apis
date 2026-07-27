"""Google OAuth 2.0 Authorization Code flow with PKCE and tamper-proof state.

Security properties:
- PKCE (S256) on every authorization request.
- `state` is a Fernet-encrypted JSON blob. Because only the backend holds the
  key, clients/attackers cannot forge or read it -> strong CSRF protection. The
  PKCE code_verifier is carried inside the encrypted state, so it never appears
  in plaintext in URLs or logs.
- A short TTL bounds the OAuth transaction.
- Only the server-configured redirect URI is ever used.
- Incremental authorization (`include_granted_scopes=true`) so each service adds
  only its own scopes to one accumulating grant.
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
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token

from app.integrations.core import crypto

AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"
TOKENINFO_URI = "https://oauth2.googleapis.com/tokeninfo"

FLOW_SIGNIN = "signin"
FLOW_CONNECT = "connect"

_GOOGLE_SCOPE_PREFIX = "https://www.googleapis.com/auth/"
_OIDC_SCOPES = frozenset({"openid", "email", "profile", "offline_access"})

# Personal Google accounts — do not set OAuth ``hd`` (hosted-domain) for these.
_CONSUMER_EMAIL_DOMAINS = frozenset({"gmail.com", "googlemail.com"})


def hosted_domain_for_hint(login_hint: str | None) -> str | None:
    """Return a Google Workspace ``hd`` value when ``login_hint`` is not consumer Gmail.

    Chrome Custom Tabs reuse the phone's Chrome Google session. ``login_hint`` is
    soft; for Workspace emails, ``hd`` steers the account chooser away from a
    personal @gmail.com session that is already signed into Chrome.
    """
    if not login_hint or "@" not in login_hint:
        return None
    domain = login_hint.rsplit("@", 1)[-1].strip().lower()
    if not domain or domain in _CONSUMER_EMAIL_DOMAINS:
        return None
    return domain


def normalize_email(raw: str | None) -> str:
    return (raw or "").strip().lower()


def connect_identity_mismatch(user, claims: dict | None) -> str | None:
    """Return an error slug when connect claims are not the Talo Google account.

    Only enforced when the user already signed in with Google (has
    ``google_subject_id``). Checks ``sub``, normalized email, and Workspace
    ``hd`` claim when present.
    """
    if not claims or not getattr(user, "google_subject_id", None):
        return None
    connected_sub = claims.get("sub")
    if connected_sub and connected_sub != user.google_subject_id:
        return "google_account_mismatch"

    user_email = normalize_email(getattr(user, "email", None))
    claim_email = normalize_email(claims.get("email"))
    if user_email and claim_email and user_email != claim_email:
        return "google_account_mismatch"

    expected_hd = hosted_domain_for_hint(user_email)
    claim_hd = (claims.get("hd") or "").strip().lower() or None
    if expected_hd and claim_hd and claim_hd != expected_hd:
        return "google_account_mismatch"

    return None

REQUIRED_OAUTH_CONFIG = (
    "GOOGLE_OAUTH_CLIENT_ID",
    "GOOGLE_OAUTH_CLIENT_SECRET",
    "GOOGLE_OAUTH_REDIRECT_URI",
    "GOOGLE_TOKEN_ENCRYPTION_KEY",
)


def missing_oauth_config() -> list[str]:
    """Settings required before we can start a Google OAuth flow."""
    return [name for name in REQUIRED_OAUTH_CONFIG if not current_app.config.get(name)]


def _pkce_pair() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(os.urandom(64)).rstrip(b"=").decode("ascii")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def create_state(payload: dict) -> str:
    enriched = {**payload, "nonce": secrets.token_urlsafe(16), "ts": int(time.time())}
    return crypto.encrypt(json.dumps(enriched))


def read_state(state: str) -> dict:
    # Raises EncryptionError on a forged/tampered state (CSRF protection).
    data = json.loads(crypto.decrypt(state))
    ttl = int(current_app.config.get("OAUTH_STATE_TTL_SECONDS", 600))
    if int(time.time()) - int(data.get("ts", 0)) > ttl:
        raise ValueError("OAuth state has expired; please start again.")
    return data


def build_authorization_url(
    *,
    flow: str,
    scopes: list[str],
    user_id: str | None = None,
    service: str | None = None,
    login_hint: str | None = None,
    return_to: str | None = None,
    redirect_uri: str | None = None,
) -> tuple[str, str]:
    verifier, challenge = _pkce_pair()
    redirect_uri = redirect_uri or current_app.config["GOOGLE_OAUTH_REDIRECT_URI"]
    state = create_state({
        "flow": flow,
        "scopes": scopes,
        "user_id": user_id,
        "service": service,
        "cv": verifier,
        "return_to": return_to,
        "redirect_uri": redirect_uri,
    })
    params = {
        "client_id": current_app.config["GOOGLE_OAUTH_CLIENT_ID"],
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(scopes),
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "access_type": "offline",
        "include_granted_scopes": "true",
        # select_account: Chrome Custom Tabs reuse the last Google session; without
        # this, login_hint is often ignored when another account is already signed in.
        # consent: still required so incremental connect can obtain a refresh token.
        "prompt": "select_account consent",
    }
    if login_hint:
        params["login_hint"] = login_hint
        hd = hosted_domain_for_hint(login_hint)
        if hd:
            params["hd"] = hd
    return f"{AUTH_URI}?{urlencode(params)}", state


def exchange_code(code: str, code_verifier: str, redirect_uri: str | None = None) -> dict:
    resp = requests.post(
        TOKEN_URI,
        data={
            "client_id": current_app.config["GOOGLE_OAUTH_CLIENT_ID"],
            "client_secret": current_app.config["GOOGLE_OAUTH_CLIENT_SECRET"],
            "code": code,
            "code_verifier": code_verifier,
            "grant_type": "authorization_code",
            # Google requires the exact redirect_uri used to obtain the code.
            "redirect_uri": redirect_uri or current_app.config["GOOGLE_OAUTH_REDIRECT_URI"],
        },
        timeout=20,
    )
    resp.raise_for_status()
    return resp.json()


def exchange_server_auth_code(server_auth_code: str) -> dict:
    """Exchange a Play Services / Google Sign-In ``serverAuthCode`` for tokens.

    Native offlineAccess codes are redeemed with the Web client id/secret and
    no redirect_uri (unlike the browser Authorization Code + PKCE flow).
    """
    resp = requests.post(
        TOKEN_URI,
        data={
            "client_id": current_app.config["GOOGLE_OAUTH_CLIENT_ID"],
            "client_secret": current_app.config["GOOGLE_OAUTH_CLIENT_SECRET"],
            "code": server_auth_code,
            "grant_type": "authorization_code",
        },
        timeout=20,
    )
    resp.raise_for_status()
    return resp.json()


def _allowed_id_token_audiences() -> list[str]:
    """Client IDs that may appear as the id_token `aud` claim (web + optional iOS)."""
    audiences: list[str] = []
    for key in ("GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_IOS_CLIENT_ID"):
        value = (current_app.config.get(key) or "").strip()
        if value and value not in audiences:
            audiences.append(value)
    return audiences


def verify_id_token(token: str) -> dict:
    """Verify the Google-signed ID token and return its claims (sub/email/...)."""
    audiences = _allowed_id_token_audiences()
    if not audiences:
        raise ValueError("Google OAuth client id is not configured.")

    last_error: Exception | None = None
    for audience in audiences:
        try:
            info = google_id_token.verify_oauth2_token(
                token, google_requests.Request(), audience
            )
            if info.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
                raise ValueError("Invalid token issuer.")
            return info
        except Exception as exc:
            last_error = exc

    raise ValueError("Invalid Google id_token.") from last_error


def normalize_google_scope(scope: str) -> str:
    """Canonical Google scope URL (accepts bare ``gmail.readonly`` too)."""
    s = (scope or "").strip()
    if not s or s in _OIDC_SCOPES or "://" in s:
        return s
    return _GOOGLE_SCOPE_PREFIX + s.removeprefix(_GOOGLE_SCOPE_PREFIX)


def granted_scope_list(token_response: dict) -> list[str]:
    return [
        normalize_google_scope(s)
        for s in (token_response.get("scope") or "").split(" ")
        if s
    ]


def scopes_from_access_token(access_token: str) -> list[str]:
    """Resolve granted scopes via tokeninfo when the token response omits ``scope``."""
    if not access_token:
        return []
    resp = requests.get(
        TOKENINFO_URI,
        params={"access_token": access_token},
        timeout=15,
    )
    resp.raise_for_status()
    data = resp.json()
    return [
        normalize_google_scope(s)
        for s in (data.get("scope") or "").split(" ")
        if s
    ]


def resolve_granted_scopes(token_response: dict) -> list[str]:
    """Scopes actually on the grant — never invent service scopes client-side."""
    granted = granted_scope_list(token_response)
    if granted:
        return sorted(set(granted))
    access = token_response.get("access_token")
    if not access:
        return []
    try:
        return sorted(set(scopes_from_access_token(access)))
    except Exception:
        return []
