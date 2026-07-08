"""Sign in with Apple — verify the native app's identity token (US-E1-API-4).

Unlike Google/Microsoft this is NOT an OAuth code exchange: the iOS app
(``expo-apple-authentication``) hands us a signed JWT (the *identity token*),
and we verify it against Apple's public JWKS. So this lives in ``auth/`` next to
``session.py`` rather than in an ``integrations/*`` connector.

Verification checks (via PyJWT): RS256 signature against Apple's published keys,
``iss == https://appleid.apple.com``, ``aud == APPLE_CLIENT_ID``, and ``exp``.
The JWKS is cached in-process (PyJWKClient) so we don't fetch keys per request.
"""
from __future__ import annotations

import jwt
from flask import current_app
from jwt import PyJWKClient

APPLE_ISSUER = "https://appleid.apple.com"
APPLE_JWKS_URL = "https://appleid.apple.com/auth/keys"

# Cache the JWKS client across requests (it caches Apple's signing keys).
_jwks_client: PyJWKClient | None = None


def _get_jwks_client() -> PyJWKClient:
    global _jwks_client
    if _jwks_client is None:
        _jwks_client = PyJWKClient(APPLE_JWKS_URL)
    return _jwks_client


def verify_apple_identity_token(identity_token: str) -> dict:
    """Verify an Apple identity token and return its claims (``sub``, ``email``…).

    Raises ``ValueError`` on any verification failure (bad signature, wrong
    audience/issuer, expired) — the caller maps that to a 401.
    """
    audience = (current_app.config.get("APPLE_CLIENT_ID") or "").strip()
    if not audience:
        raise ValueError("Apple client id is not configured.")

    try:
        signing_key = _get_jwks_client().get_signing_key_from_jwt(identity_token)
        return jwt.decode(
            identity_token,
            signing_key.key,
            algorithms=["RS256"],
            audience=audience,
            issuer=APPLE_ISSUER,
        )
    except Exception as exc:  # PyJWTError, PyJWKClientError, network, etc.
        raise ValueError("Invalid Apple identity token.") from exc
