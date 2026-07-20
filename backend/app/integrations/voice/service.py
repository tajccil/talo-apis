"""Provider selection — the one place that maps ``VOICE_PROVIDER`` to a class.

The API layer calls :func:`build_provider` per request; adding a new backend
(Azure / OpenAI / ElevenLabs) means adding one branch here plus a provider
module, with no change to the routes. Tests inject a fake by monkeypatching
:func:`build_provider` (mirroring how the weather endpoint tests patch the
connector) or by passing ``override=``.
"""
from __future__ import annotations

from typing import Any, Mapping

from app.integrations.voice.base import VoiceProvider, VoiceUnavailableError
from app.integrations.voice.stub_provider import StubVoiceProvider

#: default provider — deterministic, credential-free, never calls a third party.
DEFAULT_PROVIDER = "stub"


def build_provider(config: Mapping[str, Any], *, override: VoiceProvider | None = None) -> VoiceProvider:
    """Return the active :class:`VoiceProvider` for this request.

    ``override`` is the dependency-injection seam (tests / future callers).
    An unknown ``VOICE_PROVIDER`` raises :class:`VoiceUnavailableError` (503)
    rather than a 500, keeping a misconfiguration a controlled outage."""
    if override is not None:
        return override

    name = str(config.get("VOICE_PROVIDER") or DEFAULT_PROVIDER).strip().lower()

    if name == "stub":
        return StubVoiceProvider()

    if name == "google":
        # Imported lazily: the Google provider defers its optional SDK import
        # into the call path, but keeping this import local also means a typo in
        # the module never affects the default stub path.
        from app.integrations.google.speech_connector import GoogleSpeechProvider

        return GoogleSpeechProvider(config)

    raise VoiceUnavailableError(f"Unknown voice provider '{name}'.")


def active_provider_name(config: Mapping[str, Any]) -> str:
    """The configured provider name (for /health-style introspection)."""
    return str(config.get("VOICE_PROVIDER") or DEFAULT_PROVIDER).strip().lower()
