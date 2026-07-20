"""US-E7-API-1 — Hybrid push service and device registry.

Covers the two endpoints (register/unregister), the send-eligibility engine
(2/day cap, 21:00-07:00 device-local quiet hours), the pluggable PushClient
(disabled by default, fail-closed on timeout/error), user-scoping/authorization,
validation, model serialization, and the OpenAPI/blueprint wiring.

Everything runs against mongomock via the shared conftest fixtures; no real
FCM/APNs is ever contacted (a fake client is injected).
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

import app.push.push_service as push_service
from app.models.device_token import DeviceToken
from app.models.push_notification_log import PushNotificationLog
from app.push.push_client import PushResult
from app.push.push_service import (
    device_local_date,
    is_quiet_hours,
    send_push_if_enabled,
)


# --- helpers -------------------------------------------------------------
class FakePushClient:
    """Records calls; returns a configurable result (default: a real send)."""

    def __init__(self, result: PushResult | None = None):
        self.result = result if result is not None else PushResult(status="sent", sent=True)
        self.calls: list[dict] = []

    def send(self, *, platform, push_token, title, body):
        self.calls.append(
            {"platform": platform, "push_token": push_token, "title": title, "body": body}
        )
        return self.result


class RaisingPushClient:
    """Raises to exercise the fail-closed timeout/error path."""

    def __init__(self, exc: Exception):
        self.exc = exc
        self.calls = 0

    def send(self, *, platform, push_token, title, body):
        self.calls += 1
        raise self.exc


def _register_payload(**overrides):
    payload = {
        "push_token": "ExponentPushToken[abc123]",
        "platform": "ios",
        "timezone_offset_minutes": 0,
    }
    payload.update(overrides)
    return payload


@pytest.fixture(autouse=True)
def _reset_breaker():
    """The push circuit breaker is process-wide; reset it between tests so one
    test's induced failures never leak into the next."""
    push_service._push_breaker.reset()
    yield
    push_service._push_breaker.reset()


# --- register: auth + happy path ----------------------------------------
def test_register_requires_auth(client):
    r = client.post("/api/push/register", json=_register_payload())
    assert r.status_code == 401


def test_register_stores_token(client, make_user, auth_headers):
    user = make_user()
    r = client.post("/api/push/register", json=_register_payload(), headers=auth_headers(user))
    assert r.status_code == 200
    body = r.get_json()
    assert body["platform"] == "ios"
    assert body["enabled"] is True
    assert body["timezone_offset_minutes"] == 0
    device = DeviceToken.objects(user_id=str(user.id)).first()
    assert device is not None
    assert device.push_token == "ExponentPushToken[abc123]"
    assert device.user_id == str(user.id)
    assert device.deleted_at is None


def test_register_response_never_exposes_token(client, make_user, auth_headers):
    user = make_user()
    r = client.post("/api/push/register", json=_register_payload(), headers=auth_headers(user))
    assert "push_token" not in r.get_json()


def test_register_returns_request_id_header(client, make_user, auth_headers):
    user = make_user()
    r = client.post("/api/push/register", json=_register_payload(), headers=auth_headers(user))
    assert r.headers.get("X-Request-Id")


# --- register: validation ------------------------------------------------
def test_register_rejects_invalid_platform(client, make_user, auth_headers):
    user = make_user()
    r = client.post(
        "/api/push/register",
        json=_register_payload(platform="windows"),
        headers=auth_headers(user),
    )
    assert r.status_code == 400
    body = r.get_json()
    assert body["error"] == "invalid_platform"
    assert body["request_id"]
    assert r.headers.get("X-Request-Id")


def test_register_rejects_missing_push_token(client, make_user, auth_headers):
    user = make_user()
    payload = _register_payload()
    payload.pop("push_token")
    r = client.post("/api/push/register", json=payload, headers=auth_headers(user))
    assert r.status_code == 400
    assert r.get_json()["error"] == "invalid_push_token"


def test_register_rejects_empty_push_token(client, make_user, auth_headers):
    user = make_user()
    r = client.post(
        "/api/push/register", json=_register_payload(push_token="   "), headers=auth_headers(user)
    )
    assert r.status_code == 400
    assert r.get_json()["error"] == "invalid_push_token"


def test_register_rejects_missing_timezone(client, make_user, auth_headers):
    user = make_user()
    payload = _register_payload()
    payload.pop("timezone_offset_minutes")
    r = client.post("/api/push/register", json=payload, headers=auth_headers(user))
    assert r.status_code == 400
    assert r.get_json()["error"] == "invalid_timezone"


@pytest.mark.parametrize("bad", ["abc", 1.5, True, None, [1]])
def test_register_rejects_non_integer_timezone(client, make_user, auth_headers, bad):
    user = make_user()
    r = client.post(
        "/api/push/register",
        json=_register_payload(timezone_offset_minutes=bad),
        headers=auth_headers(user),
    )
    assert r.status_code == 400
    assert r.get_json()["error"] == "invalid_timezone"


def test_register_rejects_out_of_range_timezone(client, make_user, auth_headers):
    user = make_user()
    r = client.post(
        "/api/push/register",
        json=_register_payload(timezone_offset_minutes=10000),
        headers=auth_headers(user),
    )
    assert r.status_code == 400
    assert r.get_json()["error"] == "invalid_timezone"


def test_register_rejects_non_object_body(client, make_user, auth_headers):
    user = make_user()
    r = client.post(
        "/api/push/register",
        data="not-json",
        content_type="application/json",
        headers=auth_headers(user),
    )
    assert r.status_code == 400
    assert r.get_json()["error"] == "validation_error"


def test_register_accepts_negative_offset(client, make_user, auth_headers):
    user = make_user()
    r = client.post(
        "/api/push/register",
        json=_register_payload(timezone_offset_minutes=-300, platform="android"),
        headers=auth_headers(user),
    )
    assert r.status_code == 200
    assert r.get_json()["timezone_offset_minutes"] == -300


# --- register: idempotency / revival ------------------------------------
def test_register_duplicate_upserts_no_duplicate_row(client, make_user, auth_headers):
    user = make_user()
    h = auth_headers(user)
    client.post("/api/push/register", json=_register_payload(), headers=h)
    r2 = client.post(
        "/api/push/register",
        json=_register_payload(platform="android", timezone_offset_minutes=60),
        headers=h,
    )
    assert r2.status_code == 200
    rows = DeviceToken.objects(user_id=str(user.id))
    assert rows.count() == 1
    assert rows.first().platform == "android"
    assert rows.first().timezone_offset_minutes == 60


def test_reregister_revives_soft_deleted_row(client, make_user, auth_headers):
    user = make_user()
    h = auth_headers(user)
    client.post("/api/push/register", json=_register_payload(), headers=h)
    client.post("/api/push/unregister", json={"push_token": "ExponentPushToken[abc123]"}, headers=h)
    r = client.post("/api/push/register", json=_register_payload(), headers=h)
    assert r.status_code == 200
    rows = DeviceToken.objects(user_id=str(user.id))
    assert rows.count() == 1
    revived = rows.first()
    assert revived.deleted_at is None
    assert revived.enabled is True


def test_multiple_devices_per_user(client, make_user, auth_headers):
    user = make_user()
    h = auth_headers(user)
    client.post("/api/push/register", json=_register_payload(push_token="tok-A"), headers=h)
    client.post("/api/push/register", json=_register_payload(push_token="tok-B"), headers=h)
    assert DeviceToken.objects(user_id=str(user.id)).count() == 2


def test_users_are_isolated(client, make_user, auth_headers):
    a = make_user(email="a@example.com")
    b = make_user(email="b@example.com")
    client.post("/api/push/register", json=_register_payload(push_token="tok-A"), headers=auth_headers(a))
    client.post("/api/push/register", json=_register_payload(push_token="tok-B"), headers=auth_headers(b))
    assert DeviceToken.objects(user_id=str(a.id)).count() == 1
    assert DeviceToken.objects(user_id=str(a.id)).first().push_token == "tok-A"
    assert DeviceToken.objects(user_id=str(b.id)).first().push_token == "tok-B"


# --- unregister ----------------------------------------------------------
def test_unregister_requires_auth(client):
    r = client.post("/api/push/unregister", json={"push_token": "x"})
    assert r.status_code == 401


def test_unregister_soft_deletes(client, make_user, auth_headers):
    user = make_user()
    h = auth_headers(user)
    client.post("/api/push/register", json=_register_payload(), headers=h)
    r = client.post(
        "/api/push/unregister", json={"push_token": "ExponentPushToken[abc123]"}, headers=h
    )
    assert r.status_code == 200
    assert r.get_json() == {"unregistered": True}
    device = DeviceToken.objects(user_id=str(user.id)).first()
    assert device.deleted_at is not None
    assert device.enabled is False


def test_unregister_idempotent_for_unknown_token(client, make_user, auth_headers):
    user = make_user()
    r = client.post("/api/push/unregister", json={"push_token": "never-seen"}, headers=auth_headers(user))
    assert r.status_code == 200
    assert r.get_json() == {"unregistered": True}


def test_unregister_rejects_missing_token(client, make_user, auth_headers):
    user = make_user()
    r = client.post("/api/push/unregister", json={}, headers=auth_headers(user))
    assert r.status_code == 400
    assert r.get_json()["error"] == "validation_error"


def test_unregister_cannot_delete_another_users_token(client, make_user, auth_headers):
    owner = make_user(email="owner@example.com")
    attacker = make_user(email="attacker@example.com")
    client.post("/api/push/register", json=_register_payload(push_token="shared-tok"), headers=auth_headers(owner))
    # Attacker tries to unregister the owner's token by value.
    r = client.post("/api/push/unregister", json={"push_token": "shared-tok"}, headers=auth_headers(attacker))
    assert r.status_code == 200  # non-leaky
    owner_device = DeviceToken.objects(user_id=str(owner.id)).first()
    assert owner_device.deleted_at is None  # NOT deleted
    assert owner_device.enabled is True


# --- quiet-hours boundaries ---------------------------------------------
def test_quiet_hours_boundary_2100_suppressed():
    # 21:00 local exactly -> quiet (start inclusive).
    now = datetime(2026, 7, 15, 21, 0, 0, tzinfo=timezone.utc)
    assert is_quiet_hours(now, 0) is True


def test_quiet_hours_boundary_0700_allowed():
    # 07:00 local exactly -> allowed (end exclusive).
    now = datetime(2026, 7, 15, 7, 0, 0, tzinfo=timezone.utc)
    assert is_quiet_hours(now, 0) is False


def test_quiet_hours_midnight_and_evening():
    assert is_quiet_hours(datetime(2026, 7, 15, 0, 0, tzinfo=timezone.utc), 0) is True
    assert is_quiet_hours(datetime(2026, 7, 15, 22, 30, tzinfo=timezone.utc), 0) is True
    assert is_quiet_hours(datetime(2026, 7, 15, 6, 59, tzinfo=timezone.utc), 0) is True


def test_quiet_hours_daytime_allowed():
    assert is_quiet_hours(datetime(2026, 7, 15, 12, 0, tzinfo=timezone.utc), 0) is False


def test_quiet_hours_uses_device_offset():
    # 02:00 UTC, but offset +600 (e.g. Australia) -> local 12:00 -> allowed.
    now = datetime(2026, 7, 15, 2, 0, tzinfo=timezone.utc)
    assert is_quiet_hours(now, 600) is False
    # Same instant, offset 0 -> local 02:00 -> quiet.
    assert is_quiet_hours(now, 0) is True


def test_device_local_date_shifts_with_offset():
    now = datetime(2026, 7, 15, 23, 30, tzinfo=timezone.utc)
    assert device_local_date(now, 0) == "2026-07-15"
    assert device_local_date(now, 60) == "2026-07-16"  # crosses local midnight
    assert device_local_date(now, -24 * 60 + 1) is not None  # doesn't blow up


# --- send eligibility ----------------------------------------------------
def _make_device(user, offset=0, token="tok", platform="ios"):
    return DeviceToken(
        user_id=str(user.id), push_token=token, platform=platform, timezone_offset_minutes=offset
    ).save()


DAYTIME = datetime(2026, 7, 15, 12, 0, tzinfo=timezone.utc)


def test_send_noop_when_push_disabled(app, make_user):
    app.config["PUSH_ENABLED"] = False
    user = make_user()
    _make_device(user)
    fake = FakePushClient()
    assert send_push_if_enabled(user, "brief_ready", "t", "b", now_utc=DAYTIME, client=fake) is False
    assert fake.calls == []
    assert PushNotificationLog.objects(user_id=str(user.id)).count() == 0


def test_send_noop_when_no_device(app, make_user):
    app.config["PUSH_ENABLED"] = True
    user = make_user()
    fake = FakePushClient()
    assert send_push_if_enabled(user, "brief_ready", "t", "b", now_utc=DAYTIME, client=fake) is False
    assert fake.calls == []


def test_send_delivers_within_limits(app, make_user):
    app.config["PUSH_ENABLED"] = True
    user = make_user()
    _make_device(user)
    fake = FakePushClient()
    assert send_push_if_enabled(user, "brief_ready", "t", "b", now_utc=DAYTIME, client=fake) is True
    assert len(fake.calls) == 1
    logs = PushNotificationLog.objects(user_id=str(user.id))
    assert logs.count() == 1
    assert logs.first().device_local_date == "2026-07-15"
    assert logs.first().notification_type == "brief_ready"


def test_send_suppressed_after_two_per_day(app, make_user):
    app.config["PUSH_ENABLED"] = True
    user = make_user()
    _make_device(user)
    local_date = device_local_date(DAYTIME, 0)
    for _ in range(2):
        PushNotificationLog(user_id=str(user.id), notification_type="brief_ready", device_local_date=local_date).save()
    fake = FakePushClient()
    assert send_push_if_enabled(user, "brief_ready", "t", "b", now_utc=DAYTIME, client=fake) is False
    assert fake.calls == []  # third attempt never reaches the client


def test_send_suppressed_during_quiet_hours(app, make_user):
    app.config["PUSH_ENABLED"] = True
    user = make_user()
    _make_device(user)
    night = datetime(2026, 7, 15, 22, 0, tzinfo=timezone.utc)  # local 22:00 at offset 0
    fake = FakePushClient()
    assert send_push_if_enabled(user, "brief_ready", "t", "b", now_utc=night, client=fake) is False
    assert fake.calls == []
    assert PushNotificationLog.objects(user_id=str(user.id)).count() == 0


def test_send_allowed_on_different_day_after_cap(app, make_user):
    app.config["PUSH_ENABLED"] = True
    user = make_user()
    _make_device(user)
    # Two sends logged for YESTERDAY (device-local) — must not block today.
    yesterday = datetime(2026, 7, 14, 12, 0, tzinfo=timezone.utc)
    yday_date = device_local_date(yesterday, 0)
    for _ in range(2):
        PushNotificationLog(user_id=str(user.id), notification_type="brief_ready", device_local_date=yday_date).save()
    fake = FakePushClient()
    assert send_push_if_enabled(user, "brief_ready", "t", "b", now_utc=DAYTIME, client=fake) is True
    assert len(fake.calls) == 1


def test_cap_is_scoped_per_user(app, make_user):
    app.config["PUSH_ENABLED"] = True
    a = make_user(email="a@example.com")
    b = make_user(email="b@example.com")
    _make_device(a, token="tok-a")
    _make_device(b, token="tok-b")
    local_date = device_local_date(DAYTIME, 0)
    # A is at the cap; B has zero.
    for _ in range(2):
        PushNotificationLog(user_id=str(a.id), notification_type="brief_ready", device_local_date=local_date).save()
    fake = FakePushClient()
    assert send_push_if_enabled(a, "brief_ready", "t", "b", now_utc=DAYTIME, client=fake) is False
    assert send_push_if_enabled(b, "brief_ready", "t", "b", now_utc=DAYTIME, client=fake) is True


def test_send_to_multiple_devices_logs_one_row(app, make_user):
    app.config["PUSH_ENABLED"] = True
    user = make_user()
    _make_device(user, token="tok-1")
    _make_device(user, token="tok-2")
    fake = FakePushClient()
    assert send_push_if_enabled(user, "brief_ready", "t", "b", now_utc=DAYTIME, client=fake) is True
    assert len(fake.calls) == 2  # delivered to both devices
    assert PushNotificationLog.objects(user_id=str(user.id)).count() == 1  # one cap-ledger row


def test_soft_deleted_device_is_not_sent_to(app, make_user):
    app.config["PUSH_ENABLED"] = True
    user = make_user()
    d = _make_device(user)
    d.deleted_at = datetime(2026, 7, 1, tzinfo=timezone.utc)
    d.enabled = False
    d.save()
    fake = FakePushClient()
    assert send_push_if_enabled(user, "brief_ready", "t", "b", now_utc=DAYTIME, client=fake) is False
    assert fake.calls == []


# --- fail-closed on timeout / error / circuit breaker -------------------
def test_send_fails_closed_on_timeout(app, make_user):
    app.config["PUSH_ENABLED"] = True
    user = make_user()
    _make_device(user)
    client_ = RaisingPushClient(TimeoutError("upstream timed out"))
    assert send_push_if_enabled(user, "brief_ready", "t", "b", now_utc=DAYTIME, client=client_) is False
    assert PushNotificationLog.objects(user_id=str(user.id)).count() == 0  # no fake "sent"


def test_send_fails_closed_on_connection_error(app, make_user):
    app.config["PUSH_ENABLED"] = True
    user = make_user()
    _make_device(user)
    client_ = RaisingPushClient(ConnectionError("refused"))
    assert send_push_if_enabled(user, "brief_ready", "t", "b", now_utc=DAYTIME, client=client_) is False


def test_send_fails_closed_on_unexpected_exception(app, make_user):
    app.config["PUSH_ENABLED"] = True
    user = make_user()
    _make_device(user)
    client_ = RaisingPushClient(ValueError("boom"))
    assert send_push_if_enabled(user, "brief_ready", "t", "b", now_utc=DAYTIME, client=client_) is False


def test_disabled_client_result_is_not_a_send(app, make_user):
    """When the real client is disabled it returns push_disabled (sent=False), so
    send_push_if_enabled never logs a delivery."""
    app.config["PUSH_ENABLED"] = True
    user = make_user()
    _make_device(user)
    from app.push.push_client import DisabledPushClient

    assert send_push_if_enabled(user, "brief_ready", "t", "b", now_utc=DAYTIME, client=DisabledPushClient()) is False
    assert PushNotificationLog.objects(user_id=str(user.id)).count() == 0


def test_circuit_opens_after_repeated_failures(app, make_user):
    app.config["PUSH_ENABLED"] = True
    user = make_user()
    _make_device(user)
    client_ = RaisingPushClient(TimeoutError("down"))
    # fail_max=3: three failing sends open the circuit.
    for _ in range(3):
        send_push_if_enabled(user, "brief_ready", "t", "b", now_utc=DAYTIME, client=client_)
    assert push_service._push_breaker.is_open is True
    calls_before = client_.calls
    # Next attempt short-circuits — the client is not called again.
    assert send_push_if_enabled(user, "brief_ready", "t", "b", now_utc=DAYTIME, client=client_) is False
    assert client_.calls == calls_before


def test_build_push_client_disabled_by_default(app):
    from app.push.push_client import DisabledPushClient, build_push_client

    app.config["PUSH_ENABLED"] = False
    assert isinstance(build_push_client(app.config), DisabledPushClient)


def test_build_push_client_disabled_when_no_credentials(app):
    from app.push.push_client import DisabledPushClient, build_push_client

    app.config["PUSH_ENABLED"] = True
    app.config["FCM_SERVER_KEY"] = ""
    app.config["APNS_AUTH_KEY"] = ""
    app.config["APNS_KEY_ID"] = ""
    assert isinstance(build_push_client(app.config), DisabledPushClient)


# --- model serialization + indexes --------------------------------------
def test_device_to_public_dict_omits_token(app, make_user):
    user = make_user()
    d = _make_device(user, offset=-300, platform="android")
    pub = d.to_public_dict()
    assert "push_token" not in pub
    assert pub["platform"] == "android"
    assert pub["timezone_offset_minutes"] == -300
    assert pub["enabled"] is True
    assert "id" in pub


def test_device_token_declares_indexes():
    idx = DeviceToken._meta["indexes"]
    assert "user_id" in idx
    assert {"fields": ["user_id", "push_token"]} in idx


def test_push_log_declares_indexes():
    idx = PushNotificationLog._meta["indexes"]
    assert "user_id" in idx
    assert {"fields": ["user_id", "device_local_date"]} in idx


# --- wiring: blueprint + OpenAPI ----------------------------------------
def test_push_routes_are_registered(app):
    rules = {str(r) for r in app.url_map.iter_rules()}
    assert "/api/push/register" in rules
    assert "/api/push/unregister" in rules


def test_openapi_documents_push_routes_and_tag(app):
    with app.test_request_context():
        from app.api.docs import build_spec

        spec = build_spec()
    assert "post" in spec["paths"]["/api/push/register"]
    assert "post" in spec["paths"]["/api/push/unregister"]
    assert spec["paths"]["/api/push/register"]["post"]["tags"] == ["push"]
    push_tag = next(t for t in spec["tags"] if t["name"] == "push")
    assert push_tag["description"]


# --- erasure integration -------------------------------------------------
def test_erasure_purges_push_data(app, make_user):
    from app.services.erasure_service import erase_user_data

    user = make_user()
    _make_device(user)
    PushNotificationLog(user_id=str(user.id), notification_type="brief_ready", device_local_date="2026-07-15").save()
    erase_user_data(user)
    assert DeviceToken.objects(user_id=str(user.id)).count() == 0
    assert PushNotificationLog.objects(user_id=str(user.id)).count() == 0
