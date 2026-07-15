"""Shared OAuth redirect/origin manager used by BOTH the Google and Microsoft
flows, so the two providers behave identically and no logic is duplicated.

The same backend image runs unchanged across local dev, the shared dev domain
and production, so nothing about the OAuth URLs can be hardcoded per env. Two
different URLs get resolved here, both derived from the live request rather
than from a single static config value:

1. ``redirect_uri`` -- the callback we hand Google/Microsoft. It must be the
   fixed ``/api/<provider>/oauth/callback`` path on the origin the browser
   actually reached us through (so the provider bounces back to a reachable
   host, never a stale ``localhost`` baked into an env var). Derived from the
   request Host + forwarded scheme, validated against the allow-list, and
   stored in the encrypted OAuth ``state`` so the code-exchange step reuses the
   byte-identical value (Google/Microsoft reject a mismatch).

2. ``return_to`` -- the frontend to send the browser back to once sign-in
   succeeds. Captured from an explicit ``return_to`` param, else the ``Origin``
   header, else ``Referer`` -- each validated against the allow-list. By the
   time the callback lands, the browser is on the backend's domain, so this has
   to be captured up front and carried through ``state``.

Everything is validated against ``ALLOWED_ORIGINS`` before use: we never build
a redirect from an unvalidated Host/Origin/Referer/param, so there is no open
redirect and no Host-header-injection path to a stolen auth code.
"""
from __future__ import annotations

from urllib.parse import urlencode, urlparse

from flask import current_app, redirect, request

# Deep-link schemes the mobile app registers (talofrontend://auth/callback).
_MOBILE_RETURN_SCHEMES = frozenset({"talofrontend"})


def _allowed_origins() -> set[str]:
    return {item.rstrip("/") for item in current_app.config["ALLOWED_ORIGINS"]}


def origin_allowed(url: str) -> bool:
    """True if ``url`` belongs to an allow-listed origin (or a mobile scheme)."""
    parsed = urlparse(url)
    if parsed.scheme in _MOBILE_RETURN_SCHEMES:
        return True
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    origin = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    return origin in _allowed_origins()


def is_mobile_return(url: str | None) -> bool:
    """A native deep link (talofrontend://...) cannot carry a cookie, so those
    flows get the session token in the URL instead."""
    return bool(url) and urlparse(url).scheme in _MOBILE_RETURN_SCHEMES


def request_origin() -> str:
    """The origin the browser used to reach this backend, honoring the scheme a
    TLS-terminating reverse proxy forwards (X-Forwarded-Proto) so we don't emit
    ``http`` behind an HTTPS edge."""
    scheme = request.headers.get("X-Forwarded-Proto", request.scheme).split(",")[0].strip()
    return f"{scheme}://{request.host}"


def backend_redirect_uri(callback_path: str, fallback: str) -> str:
    """The OAuth ``redirect_uri`` to hand the provider: ``callback_path`` on
    whichever backend origin the browser reached us through, but only if that
    origin is allow-listed. Falls back to the configured value otherwise (tests,
    server-to-server, or an origin we don't recognise) -- never trusts an
    unvalidated Host header, which would let an attacker capture the auth code.
    """
    origin = request_origin()
    if origin in _allowed_origins():
        return f"{origin}{callback_path}"
    return fallback


def infer_return_to() -> str | None:
    """Best-effort frontend origin when the caller passes no explicit
    ``return_to``: the browser-set ``Origin`` header, then ``Referer``, each
    validated against the allow-list. Returns None if neither validates."""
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
    """The ``return_to`` to persist in OAuth state: an explicit value (already
    validated by the caller) or, failing that, one inferred from request
    headers. None means the callback falls back to ``get_frontend_base_url``.
    """
    return explicit or infer_return_to()


def get_frontend_base_url() -> str:
    """The frontend origin to redirect to when no return_to/Origin/Referer was
    captured for this OAuth transaction -- e.g. a client that hasn't picked up
    the return_to fix yet, a proxy stripping those headers, or an error that
    happens before OAuth state is even decoded (invalid_state, missing_code).

    This is the tier that stops those cases from ever resolving to a bare
    ``FRONTEND_URL`` default: FRONTEND_URL_BY_HOST maps the backend Host THIS
    request arrived on (e.g. apis.talo.cortexcraft.com, deterministic per
    deployment since it's whatever the OAuth callback is registered as) to the
    frontend origin that same deployment serves (e.g. https://talo.cortexcraft.com).
    No domain name is hardcoded here -- the mapping lives in config, so the
    same code runs unchanged in local dev, the shared dev domain, and prod.
    """
    mapping = current_app.config.get("FRONTEND_URL_BY_HOST") or {}
    return mapping.get(request.host, current_app.config["FRONTEND_URL"])


def redirect_to_client(return_to: str, **params):
    query = urlencode(params) if params else ""
    target = return_to if not query else f"{return_to}{'&' if '?' in return_to else '?'}{query}"
    return redirect(target)
