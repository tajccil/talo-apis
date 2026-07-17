"""Approximate, city-level geolocation from a request IP — WEATHER ONLY.

The browser is the source of truth for "where is the user": it sends the device
position per request (see ``app.automation.location``) and pings a fresh fix to
the backend (see ``app.services.location_service``). But on desktop there is no
GPS, and the browser's network-location provider can be blocked (corporate proxy,
antivirus HTTPS scanning, a captive portal presenting a mismatched cert) — so no
coordinates ever reach us and a plain "what's the weather" would have to ask
"which city?".

This module fills only that gap: it maps the request IP to an APPROXIMATE
lat/lng + city so a weather query can still answer for roughly-here. It is
intentionally coarse and MUST NOT feed "where am I" / exact-location, directions,
or the travel planner — see ``collect_service._resolve_here``, which only ever
consults it for the weather tools. Everything here is best-effort: any failure
(disabled, private IP, provider down, malformed body) yields ``None`` so the
caller degrades to asking, never to an error.

Results are cached in-process per IP for a short window so a burst of turns from
one client costs at most one upstream call.
"""
from __future__ import annotations

import ipaddress
import threading
import time

import requests

from app.automation.location import normalize_user_location

# Per-IP cache. IP location changes rarely within a session; a short TTL keeps a
# chatty client from re-hitting the provider on every turn while still letting a
# genuinely moved/roaming client refresh within a few minutes.
_CACHE_TTL_SECONDS = 10 * 60
_cache: dict[str, tuple[float, dict | None]] = {}
_cache_lock = threading.Lock()


def _is_public_ip(ip: str) -> bool:
    """Only public, routable IPs can be geolocated. Loopback/private/reserved
    (dev, LAN, carrier-NAT edge cases) can't be, so we skip the call entirely."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return not (
        addr.is_private or addr.is_loopback or addr.is_link_local
        or addr.is_reserved or addr.is_multicast or addr.is_unspecified
    )


def _cache_get(ip: str, now: float) -> dict | None | object:
    """Return the cached value (possibly ``None``), or the ``_MISS`` sentinel."""
    with _cache_lock:
        hit = _cache.get(ip)
        if hit is not None and now - hit[0] < _CACHE_TTL_SECONDS:
            return hit[1]
    return _MISS


def _cache_put(ip: str, now: float, value: dict | None) -> None:
    with _cache_lock:
        _cache[ip] = (now, value)


_MISS = object()


def _parse_provider_body(body: dict) -> dict | None:
    """Normalize a provider JSON body to ``{lat, lng, city, approx: True}``.

    Accepts the common field spellings (ipapi.co uses ``latitude``/``longitude``/
    ``city``; others use ``lat``/``lon``) via ``normalize_user_location``, and
    treats an error body (e.g. ipapi.co returns ``{"error": true, ...}`` for a
    reserved IP or rate-limit) as no location."""
    if not isinstance(body, dict) or body.get("error"):
        return None
    coords = normalize_user_location({
        "lat": body.get("latitude", body.get("lat")),
        "lng": body.get("longitude", body.get("lon", body.get("lng"))),
    })
    if coords is None:
        return None
    city = body.get("city") or body.get("region") or body.get("country_name")
    return {
        "lat": coords["lat"],
        "lng": coords["lng"],
        "city": (str(city).strip() or None) if city else None,
        "approx": True,
    }


def locate(ip: str | None, config) -> dict | None:
    """Best-effort approximate location for a request IP.

    Returns ``{"lat", "lng", "city": str|None, "approx": True}`` or ``None``.
    Never raises. Disabled, private/loopback IPs, and any provider error all
    return ``None`` so the caller simply falls back to asking for a location.
    """
    if not config.get("IP_GEOLOCATION_ENABLED"):
        return None
    ip = (ip or "").strip()
    if not ip or not _is_public_ip(ip):
        return None

    now = time.time()
    cached = _cache_get(ip, now)
    if cached is not _MISS:
        return cached  # type: ignore[return-value]

    result: dict | None = None
    try:
        url = str(config.get("IP_GEOLOCATION_URL") or "").format(ip=ip)
        if url:
            resp = requests.get(
                url,
                timeout=int(config.get("IP_GEOLOCATION_TIMEOUT_SECONDS", 4) or 4),
                headers={"Accept": "application/json", "User-Agent": "talo-assistant/1.0"},
            )
            resp.raise_for_status()
            result = _parse_provider_body(resp.json())
    except Exception:  # noqa: BLE001 — geolocation is advisory; never break a turn
        result = None

    _cache_put(ip, now, result)
    return result


def coords_str(loc: dict | None) -> str | None:
    """The ``"lat,lng"`` string the weather/maps connectors accept."""
    if not loc:
        return None
    return f"{loc['lat']},{loc['lng']}"
