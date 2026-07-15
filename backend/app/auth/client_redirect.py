"""Origin/redirect manager shared by the Google and Microsoft OAuth flows.

The OAuth callback URIs registered with Google/Microsoft are fixed per
deployment (config.py's GOOGLE_OAUTH_REDIRECT_URI / MICROSOFT_OAUTH_REDIRECT_URI)
and never change per-request. What *is* dynamic is where we send the browser
back to once sign-in succeeds: the same backend serves local dev, the shared
dev domain, and production, each with a different frontend origin, so that
final hop can't be a single hardcoded FRONTEND_URL. Instead we capture which
frontend origin started the flow, validate it against an allow-list
(ALLOWED_ORIGINS), and carry it through the encrypted OAuth `state` -- by the
time the callback lands, the browser is talking to the backend's own domain,
not the frontend's, so there's no other reliable way to recover it.
"""
from __future__ import annotations

from urllib.parse import urlencode, urlparse

from flask import current_app, redirect, request

# Deep-link schemes the mobile app registers (talofrontend://auth/callback).
_MOBILE_RETURN_SCHEMES = frozenset({"talofrontend"})


def origin_allowed(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme in _MOBILE_RETURN_SCHEMES:
        return True
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    origin = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    allowed = {item.rstrip("/") for item in current_app.config["ALLOWED_ORIGINS"]}
    return origin in allowed


def infer_return_to() -> str | None:
    """Best-effort frontend origin for callers that don't pass ``return_to``
    explicitly: the browser-set ``Origin`` header, then ``Referer``, each
    checked against ALLOWED_ORIGINS. Never trusted blindly -- only returned if
    it validates, same bar as an explicit return_to.
    """
    origin = request.headers.get("Origin")
    if origin and origin_allowed(origin):
        return origin.rstrip("/")
    referer = request.headers.get("Referer")
    if referer:
        parsed = urlparse(referer)
        candidate = f"{parsed.scheme}://{parsed.netloc}"
        if origin_allowed(candidate):
            return candidate
    return None


def resolve_return_to(explicit: str | None) -> str | None:
    """The return_to to persist in OAuth state: an explicit value (already
    validated by the caller) or, failing that, whatever we can infer from
    request headers. Returns None if nothing validates -- callers then fall
    back to the deployment's default FRONTEND_URL.
    """
    return explicit or infer_return_to()


def redirect_to_client(return_to: str, **params):
    query = urlencode(params) if params else ""
    target = return_to if not query else f"{return_to}{'&' if '?' in return_to else '?'}{query}"
    return redirect(target)
