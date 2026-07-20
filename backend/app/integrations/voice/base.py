"""The voice provider interface and its error taxonomy.

A provider converts audio<->text. Both operations are intentionally tiny and
synchronous so any backend (a local stub, Google Cloud Speech, Azure, OpenAI,
ElevenLabs, …) can implement them. The API layer maps the errors below to HTTP
status codes; a provider must raise one of these rather than leaking a
provider-specific exception, so the routes never have to know which provider is
active (and never return a 500 for an expected condition).
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

# Audio encodings we accept on /transcribe. These mirror the names used by the
# major cloud STT APIs (Google's ``RecognitionConfig.AudioEncoding`` in
# particular) so a provider adapter can map them straight through. The set is
# validated at the API boundary; a provider may support a subset.
SUPPORTED_ENCODINGS = ("LINEAR16", "FLAC", "MULAW", "OGG_OPUS", "AMR", "AMR_WB", "WEBM_OPUS")


@dataclass(frozen=True)
class SynthesisResult:
    """Text-to-speech output: the raw audio bytes plus their MIME type.

    The API layer base64-encodes ``audio`` for the JSON response and echoes
    ``mime_type`` (default ``audio/mpeg`` for MP3, the contract's default)."""

    audio: bytes
    mime_type: str = "audio/mpeg"


# --- error taxonomy -----------------------------------------------------
class VoiceError(Exception):
    """Base for all voice-provider failures. Never leaks upstream internals."""


class VoiceUnavailableError(VoiceError):
    """The active provider cannot serve the request in a controlled way:
    credentials/config missing, the client library isn't installed, an unknown
    provider is configured, or the circuit breaker is open. -> HTTP 503."""


class VoiceUpstreamError(VoiceError):
    """The provider was reachable but failed (bad response, quota, 4xx/5xx).
    -> HTTP 502."""


class VoiceTimeoutError(VoiceError):
    """The provider did not respond within the configured timeout. -> HTTP 504."""


class VoiceProvider(ABC):
    """A pluggable speech backend. Implementations MUST be import-safe with no
    optional third-party dependency imported at module load — defer any such
    import into the call path so the app starts (and the default stub runs)
    without the provider's SDK installed."""

    #: stable identifier, also the value of ``VOICE_PROVIDER`` that selects it.
    name: str = "base"

    @abstractmethod
    def transcribe(self, audio: bytes, *, encoding: str, sample_rate_hz: int) -> str:
        """Speech-to-text. Returns the transcript, or ``""`` for silence / no
        recognizable speech (which the API surfaces as a 200, not an error).

        Raise :class:`VoiceUnavailableError` / :class:`VoiceUpstreamError` /
        :class:`VoiceTimeoutError` for the corresponding failure modes."""

    @abstractmethod
    def synthesize(self, text: str) -> SynthesisResult:
        """Text-to-speech. ``text`` is already validated (non-empty, within the
        length limit) by the API layer. Returns a :class:`SynthesisResult`."""
