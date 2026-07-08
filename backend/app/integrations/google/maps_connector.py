"""Google Maps / Places / Routes connector.

This is NOT per-user OAuth data: it uses a server-side API key (never sent to the
browser). Map *display* is served through a backend Static Maps proxy
(/api/maps/static-map) so the key stays on the server. All actions are read-only.

We never access a user's private Maps history or location/timeline data.
"""
from __future__ import annotations

from urllib.parse import urlencode

import requests
from flask import current_app

from app.integrations.core.base_connector import READ, GoogleConnector
from app.integrations.core.permission_policy import IntegrationError, MapsNotConfiguredError

PLACES_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
PLACE_DETAILS_URL = "https://places.googleapis.com/v1/places/{place_id}"
ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
ROUTE_MATRIX_URL = "https://routes.googleapis.com/distanceMatrix/v2:computeRouteMatrix"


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
         "description": "Distance, duration, and a map between two places.",
         "params": {"origin": "address or 'lat,lng'", "destination": "address or 'lat,lng'",
                    "travel_mode": "DRIVE|WALK|BICYCLE|TRANSIT"}},
        {"name": "distance_matrix", "mode": READ,
         "description": "Distances/durations between multiple origins and destinations.",
         "params": {"origins": "[address]", "destinations": "[address]", "travel_mode": "DRIVE"}},
    ]

    # Maps does not use OAuth -- override the OAuth-based behaviors.
    def _api_key(self) -> str:
        key = current_app.config.get("GOOGLE_MAPS_API_KEY")
        if not key:
            raise MapsNotConfiguredError("GOOGLE_MAPS_API_KEY is not configured on the server.")
        return key

    def validate_permissions(self) -> None:
        self._api_key()

    def connection_status(self) -> dict:
        configured = bool(current_app.config.get("GOOGLE_MAPS_API_KEY"))
        return {
            "service": "maps",
            "label": self.label,
            "description": "Place search, distances, and directions via a server API key.",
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
        resp = requests.post(
            PLACES_SEARCH_URL,
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": self._api_key(),
                "X-Goog-FieldMask": "places.id,places.displayName,places.formattedAddress,places.location,places.rating",
            },
            json={"textQuery": query, "maxResultCount": max_results},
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
        return {"query": query, "places": places, "count": len(places)}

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
        resp = requests.post(
            ROUTES_URL,
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": self._api_key(),
                "X-Goog-FieldMask": "routes.distanceMeters,routes.duration,routes.polyline.encodedPolyline",
            },
            json={
                # computeRoutes: origin/destination ARE Waypoint objects directly.
                # (The distanceMatrix endpoint below wraps them under "waypoint";
                # this one must not, or Google returns 400 INVALID_ARGUMENT.)
                "origin": self._waypoint(origin),
                "destination": self._waypoint(destination),
                "travelMode": travel_mode,
            },
            timeout=15,
        )
        resp.raise_for_status()
        routes = resp.json().get("routes", [])
        if not routes:
            return {"origin": origin, "destination": destination, "routes": [], "count": 0}
        route = routes[0]
        polyline = (route.get("polyline") or {}).get("encodedPolyline")
        meters = route.get("distanceMeters")
        result = {
            "origin": origin,
            "destination": destination,
            "travel_mode": travel_mode,
            "distance_meters": meters,
            "distance_km": round(meters / 1000, 2) if meters else None,
            "duration": route.get("duration"),
            "encoded_polyline": polyline,
        }
        # A server-proxied static map URL (no key exposed to the browser).
        if polyline:
            result["static_map_path"] = "/api/maps/static-map?" + urlencode({"polyline": polyline})
        return result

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
                "condition": cell.get("condition"),
            })
        return {"origins": origins, "destinations": destinations, "cells": cells, "count": len(cells)}
