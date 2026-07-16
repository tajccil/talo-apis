"""Live-location store + 'where is the user right now' context.

The browser pings the device position periodically; :func:`save_location`
upserts the single latest fix per user (see :class:`UserLocation`). Everything
else in the app that needs "where is the user" — the travel planner, the daily
brief, "here"/"near me" resolution — reads it through :func:`current_context`
or :func:`coords_str_for`, so the assistant never has to ask.

Reverse geocoding is cached on the row and only refreshed when the user has
actually moved a meaningful distance, so a burst of pings from a stationary
device costs no Google calls.
"""
from __future__ import annotations

from datetime import datetime, timezone

from app.automation.location import normalize_user_location
from app.integrations.core.permission_policy import IntegrationError
from app.integrations.google.maps_connector import _haversine_km
from app.models.user_location import UserLocation
from app.models.types import utcnow

# Below this move (km) we keep the cached reverse-geocoded address instead of
# re-geocoding — a stationary device pinging every minute shouldn't hammer the
# Geocoding API.
_REFRESH_ADDRESS_KM = 0.15  # ~150 m


def _parse_iso(value) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def save_location(
    user,
    raw_location,
    *,
    accuracy=None,
    timezone_name: str | None = None,
    captured_at=None,
) -> dict | None:
    """Upsert the user's latest device fix. Returns the public dict, or ``None``
    if the coordinates were malformed (a bad body degrades to 'no update')."""
    coords = normalize_user_location(raw_location)
    if coords is None:
        return None

    user_id = str(user.id)
    doc = UserLocation.objects(user_id=user_id).first()
    moved_km = None
    if doc is not None:
        moved_km = _haversine_km(doc.lat, doc.lng, coords["lat"], coords["lng"])
    if doc is None:
        doc = UserLocation(user_id=user_id)

    doc.lat = coords["lat"]
    doc.lng = coords["lng"]
    try:
        doc.accuracy_m = float(accuracy) if accuracy is not None else doc.accuracy_m
    except (TypeError, ValueError):
        pass
    if timezone_name:
        doc.timezone = timezone_name
    doc.captured_at = _parse_iso(captured_at) or utcnow()
    doc.updated_at = utcnow()

    # Refresh the cached address on first sight or after a real move.
    if not doc.address or moved_km is None or moved_km >= _REFRESH_ADDRESS_KM:
        doc.address = _reverse_geocode(user, coords) or doc.address

    doc.save()
    return doc.to_public_dict()


def get_latest(user) -> UserLocation | None:
    return UserLocation.objects(user_id=str(user.id)).first()


def coords_str_for(user) -> str | None:
    """The ``"lat,lng"`` string for the user's latest fix, or ``None``.

    This is the stored-location counterpart to :func:`app.automation.location.coords_str`
    (which works off a per-request payload). The travel planner and "here"
    resolution fall back to this so a user who has shared location once never
    has to repeat it.
    """
    doc = get_latest(user)
    return f"{doc.lat},{doc.lng}" if doc else None


_FRESH_WINDOW_SECONDS = 15 * 60


def _age_seconds(doc: UserLocation) -> int | None:
    if not doc.updated_at:
        return None
    ref = doc.updated_at if doc.updated_at.tzinfo else doc.updated_at.replace(tzinfo=timezone.utc)
    return int((datetime.now(timezone.utc) - ref).total_seconds())


def is_fresh(doc: UserLocation | None) -> bool:
    """Whether a stored fix is recent enough to stand in for a live GPS read.

    Used to gate any "use the last known location" fallback (e.g. answering
    "where am I" / "here" without a fresh browser position) so a fix from
    hours or days ago is never silently presented as the user's current spot.
    """
    if doc is None:
        return False
    age_seconds = _age_seconds(doc)
    return age_seconds is not None and age_seconds <= _FRESH_WINDOW_SECONDS


def current_context(user) -> dict:
    """A compact 'live user context' the assistant can reason over.

    Never raises: a user who has never shared location just gets
    ``{"available": False}``.
    """
    doc = get_latest(user)
    if doc is None:
        return {"available": False}

    age_seconds = _age_seconds(doc)
    city, country = _split_locality(doc.address)
    return {
        "available": True,
        "lat": doc.lat,
        "lng": doc.lng,
        "coords": f"{doc.lat},{doc.lng}",
        "accuracy_m": doc.accuracy_m,
        "address": doc.address,
        "city": city,
        "country": country,
        "timezone": doc.timezone,
        "age_seconds": age_seconds,
        "is_fresh": is_fresh(doc),
        "updated_at": doc.updated_at.isoformat() if doc.updated_at else None,
    }


def _reverse_geocode(user, coords: dict) -> str | None:
    """Best-effort address for a fix. Never lets a Maps failure break a ping."""
    # Imported lazily to avoid a heavy import at module load and any cycle.
    from app.integrations.google.maps_connector import MapsConnector

    try:
        result = MapsConnector(user).execute_read_action(
            "reverse_geocode", {"location": f"{coords['lat']},{coords['lng']}"}
        )
        return result.get("address")
    except IntegrationError:
        return None
    except Exception:  # noqa: BLE001 - geocoding is advisory; never block a ping
        return None


def _split_locality(address: str | None) -> tuple[str | None, str | None]:
    """Pull a rough (city, country) out of a formatted address.

    Google formats as "Street, City, Region PostCode, Country"; the last part is
    the country and the city is usually the middle. This is a display hint, not
    authoritative parsing."""
    if not address:
        return None, None
    parts = [p.strip() for p in address.split(",") if p.strip()]
    if not parts:
        return None, None
    country = parts[-1] if len(parts) >= 2 else None
    city = parts[-3] if len(parts) >= 3 else (parts[0] if len(parts) == 1 else parts[-2])
    return city, country
