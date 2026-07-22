"""Provider-neutral voice (speech-to-text / text-to-speech) subsystem.

The API layer (``app/api/voice.py``) talks only to the abstract
:class:`~app.integrations.voice.base.VoiceProvider` via
:func:`~app.integrations.voice.service.build_provider`. Concrete providers
(a local stub, Google, and — in future — Azure / OpenAI / ElevenLabs) live
behind that interface so switching providers is a configuration change
(``VOICE_PROVIDER``) plus a small adapter, never a rewrite of the routes.

Nothing here is imported by any Epic E0–E5 module; the package is additive.
"""
from __future__ import annotations

from app.integrations.voice.base import (
    SUPPORTED_ENCODINGS,
    SynthesisResult,
    VoiceProvider,
    VoiceTimeoutError,
    VoiceUnavailableError,
    VoiceUpstreamError,
    VoiceError,
)

__all__ = [
    "SUPPORTED_ENCODINGS",
    "SynthesisResult",
    "VoiceProvider",
    "VoiceError",
    "VoiceUnavailableError",
    "VoiceUpstreamError",
    "VoiceTimeoutError",
]
