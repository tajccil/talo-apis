"""Approximate IP geolocation as a WEATHER-ONLY 'here' fallback.

When the browser can't share a device position (desktop without GPS, or a
blocked network-location provider — e.g. the ERR_CERT_COMMON_NAME_INVALID on
www.googleapis.com that TLS-intercepting antivirus/proxies cause), a weather
query should still answer for the user's approximate, IP-derived location rather
than asking "which city?".

Invariant under test: IP location is coarse, so it is used ONLY for the weather
tools. "Where am I" / directions / trip planning never see it — they still
prompt for a real, current position.
"""
from __future__ import annotations

import pytest

from app.automation import collect_service as cs
from app.services import ip_geolocation


@pytest.fixture()
def user(make_user):
    return make_user(email="ipgeo@example.com")


def _collect(user, app, message, **kw):
    return cs.collect(user, app.config, message, state={}, **kw)


class _FakeResp:
    def __init__(self, body):
        self._body = body

    def raise_for_status(self):
        return None

    def json(self):
        return self._body


@pytest.fixture(autouse=True)
def _clear_ip_cache():
    """The per-IP cache is process-global; isolate each test."""
    ip_geolocation._cache.clear()
    yield
    ip_geolocation._cache.clear()


def _stub_provider(monkeypatch, body, spy=None):
    def fake_get(url, **kw):
        if spy is not None:
            spy.append(url)
        return _FakeResp(body)
    monkeypatch.setattr(ip_geolocation.requests, "get", fake_get)


# --- ip_geolocation.locate --------------------------------------------------
BENGALURU_BODY = {"latitude": 12.9716, "longitude": 77.5946, "city": "Bengaluru"}


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.5", "192.168.1.9", "::1", "", None, "not-an-ip"])
def test_private_or_bad_ip_never_calls_provider(app, monkeypatch, ip):
    called = []
    _stub_provider(monkeypatch, BENGALURU_BODY, spy=called)
    assert ip_geolocation.locate(ip, app.config) is None
    assert called == []  # no upstream call for non-public IPs


def test_public_ip_resolves_to_approx_city(app, monkeypatch):
    _stub_provider(monkeypatch, BENGALURU_BODY)
    out = ip_geolocation.locate("8.8.8.8", app.config)
    assert out == {"lat": 12.9716, "lng": 77.5946, "city": "Bengaluru", "approx": True}


def test_result_is_cached_per_ip(app, monkeypatch):
    called = []
    _stub_provider(monkeypatch, BENGALURU_BODY, spy=called)
    ip_geolocation.locate("8.8.8.8", app.config)
    ip_geolocation.locate("8.8.8.8", app.config)
    assert len(called) == 1  # second call served from cache


def test_provider_error_body_is_no_location(app, monkeypatch):
    _stub_provider(monkeypatch, {"error": True, "reason": "RateLimited"})
    assert ip_geolocation.locate("8.8.8.8", app.config) is None


def test_disabled_returns_none(app, monkeypatch):
    called = []
    _stub_provider(monkeypatch, BENGALURU_BODY, spy=called)
    monkeypatch.setitem(app.config, "IP_GEOLOCATION_ENABLED", False)
    assert ip_geolocation.locate("8.8.8.8", app.config) is None
    assert called == []


def test_network_failure_degrades_to_none(app, monkeypatch):
    def boom(url, **kw):
        raise RuntimeError("connection reset")
    monkeypatch.setattr(ip_geolocation.requests, "get", boom)
    assert ip_geolocation.locate("8.8.8.8", app.config) is None


# --- weather uses the approximate location ----------------------------------
def test_weather_here_uses_ip_location_when_no_device_fix(app, user, monkeypatch):
    """'what's the weather' with no coords answers for the approximate city
    instead of asking which city."""
    _stub_provider(monkeypatch, BENGALURU_BODY)
    r = _collect(user, app, "what's the weather", client_ip="8.8.8.8")
    assert r["tool"] == "weather_current"
    assert r["collected"]["location"] == "Bengaluru"
    assert r["complete"] is True


def test_weather_without_ip_still_asks(app, user):
    """No device fix and no usable IP -> we ask, never guess."""
    r = _collect(user, app, "what's the weather")
    assert r["tool"] == "weather_current"
    assert r.get("complete") is not True
    assert not r["collected"].get("location")


def test_weather_falls_back_to_coords_when_provider_gives_no_city(app, user, monkeypatch):
    _stub_provider(monkeypatch, {"latitude": 12.9716, "longitude": 77.5946})
    r = _collect(user, app, "what's the weather", client_ip="8.8.8.8")
    assert r["collected"]["location"] == "12.9716,77.5946"
    assert r["complete"] is True


def test_device_location_still_wins_over_ip(app, user, monkeypatch):
    """A real per-request fix must be preferred; IP is only a last resort."""
    called = []
    _stub_provider(monkeypatch, BENGALURU_BODY, spy=called)
    r = _collect(user, app, "what's the weather",
                 user_location={"lat": 19.076, "lng": 72.8777}, client_ip="8.8.8.8")
    assert r["collected"]["location"] == "19.076,72.8777"
    assert called == []  # never consulted the IP provider


# --- the invariant: exact-location paths NEVER use IP -----------------------
def test_where_am_i_never_uses_ip(app, user, monkeypatch):
    """Exact location must come from a real device fix; an IP guess is refused."""
    _stub_provider(monkeypatch, BENGALURU_BODY)
    r = _collect(user, app, "where am i", client_ip="8.8.8.8")
    assert r["reply"] == "needs_location"


def test_directions_from_here_never_uses_ip(app, user, monkeypatch):
    _stub_provider(monkeypatch, BENGALURU_BODY)
    r = _collect(user, app, "distance from here to Gateway of India", client_ip="8.8.8.8")
    assert r["reply"] == "needs_location"
