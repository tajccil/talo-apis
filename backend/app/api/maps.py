"""Maps API: convenience read endpoints plus a Static Maps image proxy.

The Static Maps proxy keeps GOOGLE_MAPS_API_KEY server-side: the browser shows
a map by requesting our endpoint, never Google directly with the key.
"""
from __future__ import annotations

import requests
from flask import Blueprint, Response, current_app, g, jsonify, request

from app.auth.session import login_required
from app.integrations.core.permission_policy import IntegrationError, MapsNotConfiguredError
from app.integrations.google.maps_connector import MapsConnector

maps_bp = Blueprint("maps", __name__, url_prefix="/api/maps")

STATIC_MAP_URL = "https://maps.googleapis.com/maps/api/staticmap"


@maps_bp.post("/search")
@login_required
def search_places():
    data = request.get_json(silent=True) or {}
    return jsonify(MapsConnector(g.current_user).execute_read_action("search_places", data))


@maps_bp.post("/directions")
@login_required
def directions():
    data = request.get_json(silent=True) or {}
    return jsonify(MapsConnector(g.current_user).execute_read_action("get_directions", data))


@maps_bp.post("/distance-matrix")
@login_required
def distance_matrix():
    data = request.get_json(silent=True) or {}
    return jsonify(MapsConnector(g.current_user).execute_read_action("distance_matrix", data))


@maps_bp.get("/static-map")
@login_required
def static_map():
    """Proxy a Static Maps image. The API key is added server-side only."""
    api_key = current_app.config.get("GOOGLE_MAPS_API_KEY")
    if not api_key:
        raise MapsNotConfiguredError("GOOGLE_MAPS_API_KEY is not configured.")

    params = {
        "size": request.args.get("size", "640x400"),
        "scale": request.args.get("scale", "2"),
        "key": api_key,
    }
    polyline = request.args.get("polyline")
    if polyline:
        params["path"] = f"enc:{polyline}"
    for marker in request.args.getlist("markers"):
        # Flask getlist won't dedupe; pass through caller-provided markers.
        params.setdefault("markers", marker)
    if request.args.get("center"):
        params["center"] = request.args.get("center")
    if request.args.get("zoom"):
        params["zoom"] = request.args.get("zoom")

    upstream = requests.get(STATIC_MAP_URL, params=params, timeout=15)
    if upstream.status_code != 200:
        return jsonify({"error": "static_map_failed", "status": upstream.status_code}), 502
    return Response(upstream.content, mimetype=upstream.headers.get("Content-Type", "image/png"))
