"""Push send-eligibility engine + device registry logic (US-E7-API-1).

This is the server-side source of truth for:

* the device registry — upsert/soft-delete of :class:`DeviceToken`, always scoped
  to the owning user;
* the **2/day cap** — counted per device-local calendar day, not UTC day;
* the **21:00-07:00 device-local quiet hours**;
* delivery — behind the pluggable :class:`~app.push.push_client.PushClient`,
  wrapped in a 10s timeout + the shared circuit breaker, failing closed.

The single public entry point for sending is :func:`send_push_if_enabled`. It is
best-effort and NEVER raises to its caller (a brief load must never 500 because a
push attempt failed), and it NEVER logs a send it did not actually perform.

All reads/writes are scoped to ``str(user.id)`` (Security Requirements: user-scoped
queries) — a device token belonging to another user is structurally excluded.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from flask import current_app

from app.integrations.core.circuit_breaker import CircuitBreaker, CircuitOpenError
from app.models.device_token import ALLOWED_PLATFORMS, DeviceToken
from app.models.push_notification_log import PushNotificationLog
from app.models.types import utcnow
from app.push.push_client import PushResult, build_push_client

log = logging.getLogger(__name__)

# Quiet-hours window in device-local time: start inclusive, end exclusive, so a
# push is suppressed from 21:00:00 up to (but not including) 07:00:00.
QUIET_START_HOUR = 21
QUIET_END_HOUR = 7

DEFAULT_DAILY_CAP = 2

# Bounds for a sane UTC offset (minutes): -12:00 .. +14:00, the real-world range.
_MIN_OFFSET_MINUTES = -12 * 60
_MAX_OFFSET_MINUTES = 14 * 60

# One process-wide breaker for outbound push delivery. Reused from the shared
# implementation (US-E1-API-3); NOT modified here.
_push_breaker = CircuitBreaker(fail_max=3, reset_timeout=30.0, name="push")


class PushValidationError(Exception):
    """A registration payload failed validation. Carries a machine slug + message
    the API layer maps to a 400 structured error."""

    def __init__(self, slug: str, message: str):
        super().__init__(message)
        self.slug = slug
        self.message = message


# --- validation ----------------------------------------------------------
def _validate_platform(platform) -> str:
    if not isinstance(platform, str) or platform.strip().lower() not in ALLOWED_PLATFORMS:
        raise PushValidationError(
            "invalid_platform",
            f"'platform' must be one of {', '.join(ALLOWED_PLATFORMS)}.",
        )
    return platform.strip().lower()


def _validate_push_token(push_token) -> str:
    if not isinstance(push_token, str) or not push_token.strip():
        raise PushValidationError("invalid_push_token", "'push_token' is required.")
    return push_token.strip()


def _validate_offset(value) -> int:
    # bool is an int subclass — reject it explicitly so `true` isn't read as 1.
    if value is None or isinstance(value, bool) or not isinstance(value, int):
        raise PushValidationError(
            "invalid_timezone",
            "'timezone_offset_minutes' is required and must be an integer.",
        )
    if value < _MIN_OFFSET_MINUTES or value > _MAX_OFFSET_MINUTES:
        raise PushValidationError(
            "invalid_timezone",
            f"'timezone_offset_minutes' must be between {_MIN_OFFSET_MINUTES} and {_MAX_OFFSET_MINUTES}.",
        )
    return value


# --- registry ------------------------------------------------------------
def register_device_token(user, push_token, platform, timezone_offset_minutes) -> DeviceToken:
    """Upsert a device token for ``user``. Idempotent by ``(user_id, push_token)``:
    a repeat registration updates the existing row (and revives a previously
    unregistered/soft-deleted one) rather than creating a duplicate. Raises
    :class:`PushValidationError` for a bad platform/token/offset."""
    platform = _validate_platform(platform)
    push_token = _validate_push_token(push_token)
    timezone_offset_minutes = _validate_offset(timezone_offset_minutes)

    user_id = str(user.id)
    device = DeviceToken.objects(user_id=user_id, push_token=push_token).first()
    now = utcnow()
    if device is None:
        device = DeviceToken(user_id=user_id, push_token=push_token, created_at=now)
    device.platform = platform
    device.timezone_offset_minutes = timezone_offset_minutes
    device.enabled = True
    device.deleted_at = None  # revive if it was previously unregistered
    device.updated_at = now
    device.save()
    return device


def unregister_device_token(user, push_token) -> bool:
    """Soft-delete the user's device token (stamp ``deleted_at``, disable it).

    Idempotent and non-leaky: returns ``False`` when the token is unknown, already
    removed, or owned by another user — never revealing which. The API surfaces
    ``{"unregistered": true}`` regardless."""
    if not isinstance(push_token, str) or not push_token.strip():
        return False
    device = DeviceToken.objects(
        user_id=str(user.id), push_token=push_token.strip(), deleted_at=None
    ).first()
    if device is None:
        return False
    now = utcnow()
    device.enabled = False
    device.deleted_at = now
    device.updated_at = now
    device.save()
    return True


def enabled_devices(user) -> list[DeviceToken]:
    """The user's enabled, non-deleted devices, most-recently-updated first."""
    return list(
        DeviceToken.objects(user_id=str(user.id), deleted_at=None, enabled=True).order_by(
            "-updated_at"
        )
    )


# --- eligibility ---------------------------------------------------------
def _local_time(now_utc: datetime, timezone_offset_minutes: int) -> datetime:
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    return now_utc + timedelta(minutes=int(timezone_offset_minutes or 0))


def is_quiet_hours(now_utc: datetime, timezone_offset_minutes: int) -> bool:
    """True when the device-local time is within 21:00-07:00 (start inclusive,
    end exclusive: 21:00:00 is quiet, 07:00:00 is not)."""
    hour = _local_time(now_utc, timezone_offset_minutes).hour
    return hour >= QUIET_START_HOUR or hour < QUIET_END_HOUR


def device_local_date(now_utc: datetime, timezone_offset_minutes: int) -> str:
    """The device-local calendar day as ``YYYY-MM-DD`` — what the cap groups by."""
    return _local_time(now_utc, timezone_offset_minutes).date().isoformat()


def sends_today(user, local_date: str) -> int:
    """How many pushes were logged for this user on the given device-local day."""
    return PushNotificationLog.objects(user_id=str(user.id), device_local_date=local_date).count()


def _daily_cap() -> int:
    try:
        return int(current_app.config.get("PUSH_DAILY_CAP", DEFAULT_DAILY_CAP))
    except (TypeError, ValueError):
        return DEFAULT_DAILY_CAP


def _deliver(client, device: DeviceToken, title: str, body: str) -> PushResult:
    """Call the push client for one device, wrapped in the shared circuit breaker.

    Fails closed: a timeout, connection error, open circuit, or any unexpected
    exception becomes a ``PushResult(sent=False)`` — it is logged and swallowed,
    never propagated."""
    try:
        return _push_breaker.call(
            client.send,
            platform=device.platform,
            push_token=device.push_token,
            title=title,
            body=body,
        )
    except CircuitOpenError:
        log.warning("push: circuit open, skipping send")
        return PushResult(status="error", sent=False, detail="circuit_open")
    except Exception as exc:  # noqa: BLE001 -- fail closed; a push must never raise to the caller
        log.warning("push: delivery failed (%s)", type(exc).__name__)
        return PushResult(status="timeout", sent=False, detail=type(exc).__name__)


def send_push_if_enabled(
    user,
    notification_type: str,
    title: str,
    body: str,
    *,
    now_utc: datetime | None = None,
    client=None,
) -> bool:
    """The single entry point for sending a push. Returns ``True`` only when a
    notification was actually delivered to at least one device.

    Order of checks (any failing one is a no-op returning ``False``):
      1. ``PUSH_ENABLED`` off -> no-op.
      2. user has no enabled, non-deleted device -> no-op.
      3. device-local quiet hours (21:00-07:00) -> suppressed.
      4. daily cap already reached for the device-local day -> suppressed.
      5. otherwise deliver (timeout + circuit breaker); on success log ONE
         :class:`PushNotificationLog` row (the cap ledger) and return ``True``.

    Best-effort throughout: never raises; never logs a send it didn't perform.
    """
    if not current_app.config.get("PUSH_ENABLED"):
        log.debug("push: disabled, no-op for type=%s", notification_type)
        return False

    devices = enabled_devices(user)
    if not devices:
        return False

    now = now_utc or utcnow()
    # The most-recently-updated device drives quiet-hours / the cap day (a user's
    # devices share a timezone in practice).
    primary = devices[0]
    offset = primary.timezone_offset_minutes or 0

    if is_quiet_hours(now, offset):
        log.info("push: suppressed (quiet hours) type=%s", notification_type)
        return False

    local_date = device_local_date(now, offset)
    if sends_today(user, local_date) >= _daily_cap():
        log.info("push: suppressed (daily cap) type=%s date=%s", notification_type, local_date)
        return False

    push_client = client if client is not None else build_push_client(current_app.config)

    delivered = False
    for device in devices:
        result = _deliver(push_client, device, title, body)
        if result.sent:
            delivered = True

    if not delivered:
        return False

    PushNotificationLog(
        user_id=str(user.id),
        notification_type=notification_type,
        device_local_date=local_date,
        sent_at=now,
    ).save()
    return True
