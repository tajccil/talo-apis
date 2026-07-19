"""The push-delivery interface and its provider selection (US-E7-API-1).

A :class:`PushClient` turns a ``(platform, push_token, title, body)`` into a
delivered notification. The design mirrors the E6 voice provider abstraction
(``app/integrations/voice``): the service layer never knows which client is
active, and switching from the disabled no-op to real FCM/APNs delivery means
adding ONE class + one branch in :func:`build_push_client` — no change to the
routes, the eligibility logic, the models, or the tests.

**Credential state today:** FCM/APNs credentials do not exist yet (blocked on
Lucy hosting + FCM/APNs). So the default client is :class:`DisabledPushClient`,
which returns a structured ``push_disabled`` result. It NEVER pretends a push was
sent and NEVER fakes success — a disabled send is an explicit, observable no-op.

The client is import-safe: no FCM/APNs SDK is imported at module load, so the app
boots (and the whole test suite runs) with no push dependencies installed.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Mapping

# --- send-result taxonomy ------------------------------------------------
STATUS_SENT = "sent"
STATUS_PUSH_DISABLED = "push_disabled"
STATUS_NO_DEVICE = "no_device"
STATUS_SUPPRESSED_QUIET_HOURS = "suppressed_quiet_hours"
STATUS_SUPPRESSED_DAILY_CAP = "suppressed_daily_cap"
STATUS_TIMEOUT = "timeout"
STATUS_ERROR = "error"


@dataclass(frozen=True)
class PushResult:
    """The outcome of a single delivery attempt.

    ``sent`` is the single source of truth for "did a notification actually go
    out". It is ``True`` ONLY for :data:`STATUS_SENT`; every suppressed, disabled,
    timed-out, or errored outcome is ``sent=False`` so a caller can never mistake
    a no-op for a delivery.
    """

    status: str
    sent: bool = False
    detail: str = ""


class PushClient(ABC):
    """A pluggable push-delivery backend.

    Implementations MUST be import-safe (defer any optional SDK import into the
    call path) and MUST NOT raise for an ordinary "can't deliver" condition —
    return a :class:`PushResult` with ``sent=False`` instead. The eligibility
    layer wraps the call in a timeout + circuit breaker and treats a raised
    exception as a fail-closed no-op, but a well-behaved client reports its own
    controlled failures as results, not exceptions.
    """

    #: stable identifier for logs/introspection.
    name: str = "base"

    @abstractmethod
    def send(self, *, platform: str, push_token: str, title: str, body: str) -> PushResult:
        """Deliver one notification to one device token. Returns a
        :class:`PushResult`; never fakes a send it did not perform."""


class DisabledPushClient(PushClient):
    """The default client while ``PUSH_ENABLED`` is off or credentials are absent.

    Every call is a structured no-op: it returns ``PushResult(status="push_disabled",
    sent=False)``. It performs no network I/O and never reports success.
    """

    name = "disabled"

    def send(self, *, platform: str, push_token: str, title: str, body: str) -> PushResult:
        return PushResult(
            status=STATUS_PUSH_DISABLED,
            sent=False,
            detail="Push delivery is disabled (PUSH_ENABLED is off or FCM/APNs credentials are absent).",
        )


class FcmApnsPushClient(PushClient):
    """Real delivery over FCM (Android) and APNs (iOS), selected by ``platform``.

    NOT wired yet — no FCM/APNs credentials exist. When credentials land, replace
    the bodies below with real HTTP calls (use ``requests`` with
    ``timeout=config["PUSH_SEND_TIMEOUT_SECONDS"]``; the service layer already
    wraps this in a circuit breaker). Keeping the SDK/HTTP imports inside the call
    path preserves import-safety. This class is the ONLY thing that needs to
    change to go live.
    """

    name = "fcm_apns"

    def __init__(self, config: Mapping[str, Any]):
        self._config = config

    def send(self, *, platform: str, push_token: str, title: str, body: str) -> PushResult:
        # TODO(credentials): wire real FCM/APNs client. iOS -> APNs (APNS_KEY_ID /
        # APNS_TEAM_ID / APNS_AUTH_KEY), Android -> FCM (FCM_SERVER_KEY). Perform
        # the HTTP call here with timeout=self._config["PUSH_SEND_TIMEOUT_SECONDS"].
        raise NotImplementedError(
            "FcmApnsPushClient is a stub until FCM/APNs credentials are provisioned."
        )


def _credentials_present(config: Mapping[str, Any]) -> bool:
    """Whether ANY real push credential is configured.

    Even with ``PUSH_ENABLED=True`` we refuse to select the real client unless a
    credential exists, so a half-configured deployment degrades to the disabled
    no-op rather than crashing on every send."""
    return bool(
        config.get("FCM_SERVER_KEY")
        or config.get("APNS_AUTH_KEY")
        or config.get("APNS_KEY_ID")
    )


def build_push_client(
    config: Mapping[str, Any], *, override: PushClient | None = None
) -> PushClient:
    """Return the active :class:`PushClient` for the current config.

    ``override`` is the dependency-injection seam (tests / future callers),
    mirroring ``voice_service.build_provider``. The real client is selected ONLY
    when push is enabled AND a credential is present; otherwise the disabled
    no-op client is returned so a disabled/half-configured deployment never fakes
    a send.
    """
    if override is not None:
        return override
    if not config.get("PUSH_ENABLED"):
        return DisabledPushClient()
    if not _credentials_present(config):
        return DisabledPushClient()
    return FcmApnsPushClient(config)
