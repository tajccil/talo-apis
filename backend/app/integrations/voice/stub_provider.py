"""The default, dependency-free voice provider.

Why a stub is the default: the product already has working client-side STT/TTS,
and the backend voice endpoints are scaffolding for a *future* migration. Making
Google the default would require credentials + SDKs just to boot, and would let a
new subsystem reach an external service on day one. Instead ``VOICE_PROVIDER``
defaults to ``"stub"``: the endpoints are live and fully testable, the app starts
with no credentials, and nothing calls out to a third party.

The stub is deterministic (so tests can assert on it) and does no I/O, so it
needs neither a timeout nor a circuit breaker. It is explicitly NOT a real
transcriber/synthesizer — see ``docs/E6-voice-endpoints.md``.
"""
from __future__ import annotations

from app.integrations.voice.base import SynthesisResult, VoiceProvider

# Prefix stamped onto synthesized audio so a caller (or test) can tell stub
# output apart from a real provider's audio at a glance.
_STUB_AUDIO_MAGIC = b"STUBWAV\x00"


def _is_silent(audio: bytes) -> bool:
    """Treat empty or all-zero PCM as silence — the contract says silent audio
    returns ``{"text": ""}`` with a 200, never an error."""
    return not audio or not any(audio)


class StubVoiceProvider(VoiceProvider):
    """Deterministic local provider used by default and in tests."""

    name = "stub"

    #: obvious placeholder so it's unmistakable that no real STT ran.
    PLACEHOLDER_TRANSCRIPT = "[stub transcription]"

    def transcribe(self, audio: bytes, *, encoding: str, sample_rate_hz: int) -> str:
        if _is_silent(audio):
            return ""
        # Deterministic, obviously-a-stub transcript. Real providers return the
        # spoken words; the stub only proves the pipeline end to end.
        return self.PLACEHOLDER_TRANSCRIPT

    def synthesize(self, text: str) -> SynthesisResult:
        # Deterministic pseudo-audio derived from the text so the round trip is
        # observable in tests. Not playable audio — the stub never claims to be.
        audio = _STUB_AUDIO_MAGIC + text.encode("utf-8")
        return SynthesisResult(audio=audio, mime_type="audio/mpeg")
