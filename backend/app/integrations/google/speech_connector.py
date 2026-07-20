"""Google Cloud Speech-to-Text / Text-to-Speech provider — implemented but
INACTIVE by default.

This is a concrete :class:`~app.integrations.voice.base.VoiceProvider`. It is
only selected when ``VOICE_PROVIDER=google``; the default is the stub, so the
application starts and every existing feature works with **no** Google Speech
credentials and **without** the ``google-cloud-speech`` / ``google-cloud-
texttospeech`` packages installed.

Design so that "go live with Google" is config + install, not a rewrite:

* The optional SDK is imported lazily, inside the call path (``_default_*``),
  never at module load — so importing this module is always safe.
* The two upstream calls are behind injectable seams (``recognize_fn`` /
  ``synthesize_fn``), so the provider is fully unit-testable with fakes and no
  network or SDK. Production uses the default seams, which do the real Google
  mapping.
* Resilience mirrors the shared HTTP pattern (``microsoft/graph_client``): the
  shared :class:`CircuitBreaker` plus a 10-second timeout. All failures are
  translated to the voice error taxonomy so the API never returns a 500.
"""
from __future__ import annotations

from typing import Any, Callable, Mapping

from app.integrations.core.circuit_breaker import CircuitBreaker, CircuitOpenError
from app.integrations.voice.base import (
    SynthesisResult,
    VoiceProvider,
    VoiceTimeoutError,
    VoiceUnavailableError,
    VoiceUpstreamError,
)

# One breaker for all Google-speech traffic in the process (same shape as the
# Graph client's shared breaker): 3 consecutive failures open it for 30s.
_breaker = CircuitBreaker(fail_max=3, reset_timeout=30.0, name="google-speech")

# Contract's timeout (overridable via VOICE_TIMEOUT_SECONDS).
DEFAULT_TIMEOUT_SECONDS = 10

# Seam callables:
#   recognize_fn(audio: bytes, encoding: str, sample_rate_hz: int, timeout: int) -> str
#   synthesize_fn(text: str, timeout: int) -> SynthesisResult
RecognizeFn = Callable[[bytes, str, int, int], str]
SynthesizeFn = Callable[[str, int], SynthesisResult]

# A seam may raise our taxonomy directly (e.g. the SDK-missing 503 from
# ``_stt_client``); those pass through ``_guard`` unchanged rather than being
# reclassified as a 502.
_VOICE_ERRORS = (VoiceUnavailableError, VoiceUpstreamError, VoiceTimeoutError)


class GoogleSpeechProvider(VoiceProvider):
    name = "google"

    def __init__(
        self,
        config: Mapping[str, Any] | None = None,
        *,
        recognize_fn: RecognizeFn | None = None,
        synthesize_fn: SynthesizeFn | None = None,
        breaker: CircuitBreaker | None = None,
        language_code: str = "en-US",
    ) -> None:
        self._config = dict(config or {})
        # Injected seams win; otherwise the real (lazy-SDK) implementations.
        self._recognize_fn = recognize_fn or self._default_recognize
        self._synthesize_fn = synthesize_fn or self._default_synthesize
        self._breaker = breaker or _breaker
        self._language_code = language_code
        self._timeout = int(self._config.get("VOICE_TIMEOUT_SECONDS") or DEFAULT_TIMEOUT_SECONDS)

    # --- availability -------------------------------------------------
    def _credentials(self) -> str:
        """Service-account JSON path (ADC). Google client libs authenticate via
        this, NOT an API key — so we gate on it explicitly and fail closed."""
        creds = self._config.get("GOOGLE_SPEECH_CREDENTIALS")
        if not creds:
            raise VoiceUnavailableError(
                "Voice provider 'google' is not configured "
                "(set GOOGLE_SPEECH_CREDENTIALS to a service-account JSON path)."
            )
        return str(creds)

    # --- public API (breaker + timeout + error mapping) ---------------
    def transcribe(self, audio: bytes, *, encoding: str, sample_rate_hz: int) -> str:
        self._credentials()
        return self._guard(self._recognize_fn, audio, encoding, sample_rate_hz, self._timeout)

    def synthesize(self, text: str) -> SynthesisResult:
        self._credentials()
        return self._guard(self._synthesize_fn, text, self._timeout)

    def _guard(self, fn: Callable, *args):
        """Run ``fn`` through the circuit breaker, mapping every failure onto
        the voice error taxonomy (never a bare exception / 500)."""
        try:
            return self._breaker.call(fn, *args)
        except CircuitOpenError as exc:
            raise VoiceUnavailableError(
                "Google Speech is temporarily unavailable. Please try again shortly."
            ) from exc
        except _VOICE_ERRORS:  # our own errors from the seam pass through as-is
            raise
        except TimeoutError as exc:
            raise VoiceTimeoutError("Google Speech timed out.") from exc
        except Exception as exc:  # noqa: BLE001 - translate everything else
            raise VoiceUpstreamError("Google Speech request failed.") from exc

    # --- default (real) seams: lazy SDK, only run when active ----------
    def _stt_client(self):
        try:
            from google.cloud import speech  # type: ignore
        except ImportError as exc:  # SDK not installed -> controlled 503
            raise VoiceUnavailableError(
                "google-cloud-speech is not installed; install it to enable STT."
            ) from exc
        return speech, speech.SpeechClient()

    def _tts_client(self):
        try:
            from google.cloud import texttospeech  # type: ignore
        except ImportError as exc:
            raise VoiceUnavailableError(
                "google-cloud-texttospeech is not installed; install it to enable TTS."
            ) from exc
        return texttospeech, texttospeech.TextToSpeechClient()

    def _default_recognize(self, audio: bytes, encoding: str, sample_rate_hz: int, timeout: int) -> str:
        speech, client = self._stt_client()
        cfg = speech.RecognitionConfig(
            encoding=getattr(speech.RecognitionConfig.AudioEncoding, encoding),
            sample_rate_hertz=sample_rate_hz,
            language_code=self._language_code,
        )
        resp = client.recognize(config=cfg, audio=speech.RecognitionAudio(content=audio), timeout=timeout)
        results = getattr(resp, "results", None) or []
        if not results:
            return ""  # no recognizable speech -> "" (200), same as the stub
        return results[0].alternatives[0].transcript

    def _default_synthesize(self, text: str, timeout: int) -> SynthesisResult:
        tts, client = self._tts_client()
        resp = client.synthesize_speech(
            input=tts.SynthesisInput(text=text),
            voice=tts.VoiceSelectionParams(
                language_code=self._language_code,
                ssml_gender=tts.SsmlVoiceGender.NEUTRAL,
            ),
            audio_config=tts.AudioConfig(audio_encoding=tts.AudioEncoding.MP3),
            timeout=timeout,
        )
        return SynthesisResult(audio=resp.audio_content, mime_type="audio/mpeg")
