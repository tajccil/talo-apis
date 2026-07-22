"""Google Maps / Places / Routes connector.

This is NOT per-user OAuth data: it uses a server-side API key (never sent to the
browser). Map *display* is served through a backend Static Maps proxy
(/api/maps/static-map) so the key stays on the server. All actions are read-only.

We never access a user's private Maps history or location/timeline data.
"""
from __future__ import annotations

import math
from urllib.parse import urlencode

import requests
from flask import current_app

from app.integrations.core.base_connector import READ, GoogleConnector
from app.integrations.core.permission_policy import (
    IntegrationError,
    MapsNotConfiguredError,
    UpstreamServiceError,
)

PLACES_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
PLACE_DETAILS_URL = "https://places.googleapis.com/v1/places/{place_id}"
ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
ROUTE_MATRIX_URL = "https://routes.googleapis.com/distanceMatrix/v2:computeRouteMatrix"
GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"


def _humanize_duration(value) -> str | None:
    """Turn the Routes API's ``"14474s"`` seconds string into ``"4 hr 1 min"``."""
    if not value:
        return None
    try:
        secs = int(str(value).rstrip("s").strip())
    except (TypeError, ValueError):
        return None
    if secs < 60:
        return f"{secs} sec"
    hours, rem = divmod(secs, 3600)
    minutes = rem // 60
    parts = []
    if hours:
        parts.append(f"{hours} hr")
    if minutes:
        parts.append(f"{minutes} min")
    return " ".join(parts) or "0 min"

# Traffic-aware routing is only supported for these modes; WALK/BICYCLE/TRANSIT
# ignore live traffic, so we silently fall back to a plain route for them.
_TRAFFIC_MODES = {"DRIVE", "TWO_WHEELER"}


def _haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in km — a cheap 'as the crow flies' estimate for
    ranking/displaying nearby results without a second Routes call."""
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(r * 2 * math.asin(math.sqrt(a)), 2)


class MapsConnector(GoogleConnector):
    key = "maps"
    label = "Google Maps / Places / Routes"
    service_key = "maps"

    CAPABILITIES = [
        {"name": "search_places", "mode": READ, "description": "Text search for places.",
         "params": {"query": "string", "max_results": "int <= 10"}},
        {"name": "place_details", "mode": READ, "description": "Details for a place id.",
         "params": {"place_id": "string"}},
        {"name": "get_directions", "mode": READ,
         "description": "Distance, duration, and a route between two places, optionally "
                        "through multiple stops and accounting for live traffic. Use this "
                        "for 'distance from A to B', 'directions', and 'plan a route through "
                        "X and Y'.",
         "params": {"origin": "address or 'lat,lng'", "destination": "address or 'lat,lng'",
                    "intermediates": "optional [address] stops between origin and destination",
                    "travel_mode": "DRIVE|WALK|BICYCLE|TRANSIT",
                    "traffic_aware": "bool - factor in current traffic (DRIVE only)",
                    "optimize_order": "bool - reorder the stops for the fastest route"}},
        {"name": "distance_matrix", "mode": READ,
         "description": "Distances/durations between multiple origins and destinations.",
         "params": {"origins": "[address]", "destinations": "[address]", "travel_mode": "DRIVE"}},
        {"name": "reverse_geocode", "mode": READ,
         "description": "Turn coordinates into a readable street address / place name. Use "
                        "this to answer 'where am I' from the user's current location.",
         "params": {"location": "'lat,lng'"}},
        {"name": "geocode", "mode": READ,
         "description": "Turn an address or place name into coordinates ('lat,lng'). The "
                        "forward of reverse_geocode; use it to pin a destination before "
                        "routing or fetching weather for it.",
         "params": {"address": "address or place name"}},
        {"name": "nearby", "mode": READ,
         "description": "Find places of a given kind near a location, nearest first "
                        "(e.g. 'hospital', 'coffee', 'fuel', 'parking'). Each result carries "
                        "distance, rating and whether it is open now. Use this for "
                        "'find nearby X' / 'X near me'.",
         "params": {"query": "what to find, e.g. 'hospital'",
                    "location": "'lat,lng' to search around",
                    "radius": "optional int metres (default 5000)",
                    "open_now": "optional bool - only places open right now",
                    "max_results": "int <= 10"}},
    ]

    # Maps does not use OAuth -- override the OAuth-based behaviors.
    def _api_key(self) -> str:
        key = current_app.config.get("GOOGLE_MAPS_API_KEY")
        if not key:
            raise MapsNotConfiguredError("GOOGLE_MAPS_API_KEY is not configured on the server.")
        return key

    def validate_permissions(self, action: str | None = None) -> None:
        self._api_key()

    def connection_status(self) -> dict:
        configured = bool(current_app.config.get("GOOGLE_MAPS_API_KEY"))
        return {
            "service": "maps",
            "label": self.label,
            "description": "Place search, distances, and directions via a server API key.",
            "provider": self.provider,
            "requires_oauth": False,
            "connected": configured,
            "status": "available" if configured else "not_configured",
            "granted_scopes": [],
            "last_synced_at": None,
        }

    def disconnect(self) -> dict:
        return {"service": "maps", "disconnected": False,
                "message": "Maps uses a server API key; there is nothing per-user to disconnect."}

    def _waypoint(self, value: str) -> dict:
        parts = value.split(",")
        if len(parts) == 2:
            try:
                lat, lng = float(parts[0]), float(parts[1])
                return {"location": {"latLng": {"latitude": lat, "longitude": lng}}}
            except ValueError:
                pass
        return {"address": value}

    # --- reads ---
    def read_search_places(self, params: dict) -> dict:
        query = params.get("query")
        if not query:
            raise IntegrationError("'query' is required.")
        max_results = min(int(params.get("max_results", 5) or 5), 10)
        body: dict = {"textQuery": query, "maxResultCount": max_results}
        # Optional "lat,lng" bias so fuzzy queries (Majestic, Infosys) rank
        # nearby matches first when we know where the user is.
        loc = (params.get("location") or "").strip()
        if loc:
            parts = loc.split(",")
            if len(parts) == 2:
                try:
                    lat, lng = float(parts[0]), float(parts[1])
                    radius_m = int(params.get("radius_m") or 50000)
                    body["locationBias"] = {
                        "circle": {
                            "center": {"latitude": lat, "longitude": lng},
                            "radius": float(max(1000, min(radius_m, 50000))),
                        }
                    }
                except (TypeError, ValueError):
                    pass
        resp = requests.post(
            PLACES_SEARCH_URL,
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": self._api_key(),
                "X-Goog-FieldMask": "places.id,places.displayName,places.formattedAddress,places.location,places.rating",
            },
            json=body,
            timeout=15,
        )
        resp.raise_for_status()
        places = [{
            "place_id": p.get("id"),
            "name": (p.get("displayName") or {}).get("text"),
            "address": p.get("formattedAddress"),
            "location": p.get("location"),
            "rating": p.get("rating"),
        } for p in resp.json().get("places", [])]
        if places:
            top = places[0]
            summary = (f"I found {len(places)} place{'s' if len(places) != 1 else ''} for "
                       f"'{query}'. The top result is {top['name']}"
                       f"{f' ({top['address']})' if top.get('address') else ''}.")
        else:
            summary = (f"I couldn't find any places for '{query}'. "
                       "Make sure the Places API is enabled for the server's Google Maps key.")
        return {"query": query, "places": places, "count": len(places), "summary": summary}

    def read_place_details(self, params: dict) -> dict:
        place_id = params.get("place_id")
        if not place_id:
            raise IntegrationError("'place_id' is required.")
        resp = requests.get(
            PLACE_DETAILS_URL.format(place_id=place_id),
            headers={
                "X-Goog-Api-Key": self._api_key(),
                "X-Goog-FieldMask": "id,displayName,formattedAddress,location,rating,"
                                    "internationalPhoneNumber,websiteUri,currentOpeningHours",
            },
            timeout=15,
        )
        resp.raise_for_status()
        return {"place": resp.json()}

    def read_get_directions(self, params: dict) -> dict:
        origin = params.get("origin")
        destination = params.get("destination")
        if not (origin and destination):
            raise IntegrationError("'origin' and 'destination' are required.")
        travel_mode = (params.get("travel_mode") or "DRIVE").upper()

        intermediates = [s for s in (params.get("intermediates") or []) if s]
        optimize = bool(params.get("optimize_order")) and len(intermediates) > 1
        # Traffic is only meaningful for driving; asking for it on WALK/TRANSIT
        # would make Google reject the request, so gate it.
        traffic_aware = bool(params.get("traffic_aware")) and travel_mode in _TRAFFIC_MODES

        body: dict = {
            # computeRoutes: origin/destination ARE Waypoint objects directly.
            # (The distanceMatrix endpoint below wraps them under "waypoint";
            # this one must not, or Google returns 400 INVALID_ARGUMENT.)
            "origin": self._waypoint(origin),
            "destination": self._waypoint(destination),
            "travelMode": travel_mode,
        }
        if intermediates:
            body["intermediates"] = [self._waypoint(s) for s in intermediates]
        if optimize:
            body["optimizeWaypointOrder"] = True
        if traffic_aware:
            # TRAFFIC_AWARE_OPTIMAL is higher-quality but slower; AWARE is enough.
            body["routingPreference"] = "TRAFFIC_AWARE"

        field_mask = ("routes.distanceMeters,routes.duration,routes.staticDuration,"
                      "routes.polyline.encodedPolyline,routes.optimizedIntermediateWaypointIndex")
        resp = requests.post(
            ROUTES_URL,
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": self._api_key(),
                "X-Goog-FieldMask": field_mask,
            },
            json=body,
            timeout=15,
        )
        resp.raise_for_status()
        routes = resp.json().get("routes", [])
        if not routes:
            return {"origin": origin, "destination": destination,
                    "intermediates": intermediates, "routes": [], "count": 0,
                    "found": False,
                    "summary": f"I couldn't find a route to {destination}. "
                               "Double-check the place name — and make sure the Routes and "
                               "Geocoding APIs are enabled for the server's Google Maps key."}
        route = routes[0]
        polyline = (route.get("polyline") or {}).get("encodedPolyline")
        meters = route.get("distanceMeters")
        result = {
            "origin": origin,
            "destination": destination,
            "travel_mode": travel_mode,
            "distance_meters": meters,
            "distance_km": round(meters / 1000, 2) if meters else None,
            "duration": route.get("duration"),  # includes traffic when traffic_aware
            "duration_text": _humanize_duration(route.get("duration")),
            "duration_no_traffic": route.get("staticDuration"),
            "traffic_aware": traffic_aware,
            "encoded_polyline": polyline,
        }
        if intermediates:
            order = route.get("optimizedIntermediateWaypointIndex")
            result["stops"] = ([intermediates[i] for i in order] if order else intermediates)
            result["optimized"] = bool(order)
        # A server-proxied static map URL (no key exposed to the browser).
        if polyline:
            result["static_map_path"] = "/api/maps/static-map?" + urlencode({"polyline": polyline})
        result["found"] = True
        # A ready-to-display sentence so any client shows plain English, not JSON.
        dur = result["duration_text"]
        km = result["distance_km"]
        pieces = []
        if dur:
            pieces.append(f"about {dur}")
        if km:
            pieces.append(f"{km} km")
        detail = " (" + ", ".join(pieces) + ")" if pieces else ""
        traffic = " with current traffic" if traffic_aware else ""
        result["summary"] = f"{destination} is {dur or 'a short trip'} away{detail}{traffic}."
        return result

    def read_reverse_geocode(self, params: dict) -> dict:
        location = params.get("location")
        if not location:
            raise IntegrationError("'location' ('lat,lng') is required.")
        resp = requests.get(
            GEOCODE_URL,
            params={"latlng": location, "key": self._api_key()},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        # The Geocoding API returns HTTP 200 even on failure; the real outcome is
        # in ``status``. ZERO_RESULTS is a legitimate "no address here"; anything
        # else (REQUEST_DENIED when the API isn't enabled, OVER_QUERY_LIMIT, ...)
        # is a server-side error the user should see, not a silent blank.
        status = data.get("status")
        if status not in ("OK", "ZERO_RESULTS"):
            raise UpstreamServiceError(
                f"Reverse geocoding failed ({status}): "
                f"{data.get('error_message') or 'see Google Cloud Console.'}",
                provider=self.provider, service=self.service_key,
            )
        results = data.get("results", [])
        if not results:
            return {"location": location, "address": None, "found": False,
                    "summary": "I couldn't find an address for that location."}
        best = results[0]
        address = best.get("formatted_address")
        return {
            "location": location,
            "address": address,
            "place_id": best.get("place_id"),
            "found": True,
            "summary": f"You're near {address}." if address else "I found your location.",
        }

    def read_geocode(self, params: dict) -> dict:
        address = params.get("address") or params.get("query")
        if not address:
            raise IntegrationError("'address' is required.")
        resp = requests.get(
            GEOCODE_URL,
            params={"address": address, "key": self._api_key()},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        # Geocoding returns HTTP 200 even on failure; the real outcome is in
        # ``status`` (same gotcha as reverse_geocode).
        status = data.get("status")
        if status not in ("OK", "ZERO_RESULTS"):
            raise UpstreamServiceError(
                f"Geocoding failed ({status}): "
                f"{data.get('error_message') or 'see Google Cloud Console.'}",
                provider=self.provider, service=self.service_key,
            )
        results = data.get("results", [])
        if not results:
            return {"query": address, "found": False, "location": None}
        best = results[0]
        loc = (best.get("geometry") or {}).get("location") or {}
        lat, lng = loc.get("lat"), loc.get("lng")
        return {
            "query": address,
            "found": True,
            "formatted_address": best.get("formatted_address"),
            "place_id": best.get("place_id"),
            "lat": lat,
            "lng": lng,
            "location": f"{lat},{lng}" if lat is not None and lng is not None else None,
        }

    def read_nearby(self, params: dict) -> dict:
        query = params.get("query") or params.get("keyword") or params.get("type")
        location = params.get("location")
        if not query:
            raise IntegrationError("'query' is required (what to look for, e.g. 'hospital').")
        if not location:
            raise IntegrationError("'location' ('lat,lng') is required.")
        try:
            lat_s, lng_s = str(location).split(",")
            lat, lng = float(lat_s), float(lng_s)
        except (ValueError, AttributeError):
            raise IntegrationError("'location' must be 'lat,lng'.")

        radius = float(params.get("radius") or 5000)
        max_results = min(int(params.get("max_results", 5) or 5), 10)
        open_now = bool(params.get("open_now"))

        body: dict = {
            "textQuery": query,
            "maxResultCount": max_results,
            # Nearest-first is what "nearby" means; DISTANCE ranking needs a bias.
            "rankPreference": "DISTANCE",
            "locationBias": {"circle": {"center": {"latitude": lat, "longitude": lng}, "radius": radius}},
        }
        if open_now:
            body["openNow"] = True

        resp = requests.post(
            PLACES_SEARCH_URL,
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": self._api_key(),
                "X-Goog-FieldMask": "places.id,places.displayName,places.formattedAddress,"
                                    "places.location,places.rating,places.userRatingCount,"
                                    "places.regularOpeningHours.openNow",
            },
            json=body,
            timeout=15,
        )
        resp.raise_for_status()
        places = []
        for p in resp.json().get("places", []):
            ploc = p.get("location") or {}
            plat, plng = ploc.get("latitude"), ploc.get("longitude")
            distance_km = (
                _haversine_km(lat, lng, plat, plng)
                if plat is not None and plng is not None else None
            )
            places.append({
                "place_id": p.get("id"),
                "name": (p.get("displayName") or {}).get("text"),
                "address": p.get("formattedAddress"),
                "location": ploc,
                "rating": p.get("rating"),
                "rating_count": p.get("userRatingCount"),
                "open_now": (p.get("regularOpeningHours") or {}).get("openNow"),
                "distance_km": distance_km,
            })
        # Google already ranks by distance, but sort defensively so the nearest
        # is always first even if a result lacked coordinates.
        places.sort(key=lambda x: (x["distance_km"] is None, x["distance_km"] or 0))
        if places:
            top = places[0]
            dist = f" ({top['distance_km']} km away)" if top.get("distance_km") is not None else ""
            openness = ""
            if top.get("open_now") is True:
                openness = ", open now"
            elif top.get("open_now") is False:
                openness = ", currently closed"
            summary = (f"I found {len(places)} {query} nearby. "
                       f"The closest is {top['name']}{dist}{openness}.")
        else:
            summary = f"I couldn't find any {query} near you."
        return {"query": query, "location": location, "places": places,
                "count": len(places), "summary": summary}

    def read_distance_matrix(self, params: dict) -> dict:
        origins = params.get("origins") or []
        destinations = params.get("destinations") or []
        if not origins or not destinations:
            raise IntegrationError("'origins' and 'destinations' are required (non-empty lists).")
        travel_mode = (params.get("travel_mode") or "DRIVE").upper()
        resp = requests.post(
            ROUTE_MATRIX_URL,
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": self._api_key(),
                "X-Goog-FieldMask": "originIndex,destinationIndex,distanceMeters,duration,condition",
            },
            json={
                "origins": [{"waypoint": self._waypoint(o)} for o in origins],
                "destinations": [{"waypoint": self._waypoint(d)} for d in destinations],
                "travelMode": travel_mode,
            },
            timeout=20,
        )
        resp.raise_for_status()
        cells = []
        for cell in resp.json():
            meters = cell.get("distanceMeters")
            cells.append({
                "origin_index": cell.get("originIndex"),
                "destination_index": cell.get("destinationIndex"),
                "origin": origins[cell.get("originIndex", 0)] if cell.get("originIndex") is not None else None,
                "destination": destinations[cell.get("destinationIndex", 0)] if cell.get("destinationIndex") is not None else None,
                "distance_meters": meters,
                "distance_km": round(meters / 1000, 2) if meters else None,
                "duration": cell.get("duration"),
                "duration_text": _humanize_duration(cell.get("duration")),
                "condition": cell.get("condition"),
            })
        summary = None
        if cells:
            first = cells[0]
            if first.get("duration_text") or first.get("distance_km") is not None:
                bits = [b for b in (first.get("duration_text"),
                                    f"{first['distance_km']} km" if first.get("distance_km") is not None else None) if b]
                summary = (f"{first.get('origin')} → {first.get('destination')}: "
                           + ", ".join(bits) + ".") if bits else None
        return {"origins": origins, "destinations": destinations, "cells": cells,
                "count": len(cells), "summary": summary}
