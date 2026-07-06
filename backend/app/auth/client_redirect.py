"""Helpers for redirecting OAuth flows back to allowed client apps (e.g. Expo web)."""
from __future__ import annotations

from urllib.parse import urlencode, urlparse

from flask import current_app, redirect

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


def redirect_to_client(return_to: str, **params):
    query = urlencode(params) if params else ""
    target = return_to if not query else f"{return_to}{'&' if '?' in return_to else '?'}{query}"
    return redirect(target)
