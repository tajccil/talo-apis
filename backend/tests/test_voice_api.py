"""Voice API — /api/voice/transcribe and /api/voice/synthesize (US-E6-API-1).

Covers auth, every validation branch, the base64/size guards, the request_id
contract, the stub happy paths, and — via the injectable Google provider and a
monkeypatched ``build_provider`` — credential-missing (503), timeout (504),
upstream failure (502), and circuit-breaker-open (503). No real Google call or
SDK is involved anywhere; the default provider is the stub.
"""
from __future__ import annotations

import base64
from datetime import timedelta

import jwt
import pytest

from app.api import voice as voice_api
from app.integrations.core.circuit_breaker import CircuitBreaker
from app.integrations.google.speech_connector import GoogleSpeechProvider
from app.integrations.voice.base import (
    SynthesisResult,
    VoiceProvider,
    VoiceTimeoutError,
    VoiceUnavailableError,
    VoiceUpstreamError,
)
from app.integrations.voice.service import build_provider
from app.integrations.voice.stub_provider import StubVoiceProvider
from app.models.types import utcnow

TRANSCRIBE = "/api/voice/transcribe"
SYNTHESIZE = "/api/voice/synthesize"


@pytest.fixture(autouse=True)
def _reset_speech_breaker():
    """The Google provider shares ONE process-wide circuit breaker (by design).
    Reset it around every test so failure counts never leak between tests and the
    suite is order-independent (safe under pytest-randomly / xdist)."""
    from app.integrations.google import speech_connector

    speech_connector._breaker.reset()
    yield
    speech_connector._breaker.reset()


@pytest.fixture()
def user(make_user):
    return make_user(email="voice@example.com")


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _good_audio_body(**over):
    body = {"audio_base64": _b64(b"\x01\x02\x03\x04"), "encoding": "LINEAR16", "sample_rate_hz": 16000}
    body.update(over)
    return body


def _expired_token(app, user) -> str:
    """An expired session JWT, minted with the SAME utilities issue_session_token
    uses (project convention) — just with exp in the past."""
    now = utcnow()
    payload = {
        "sub": str(user.id),
        "email": user.email,
        "sepoch": int(user.session_epoch or 0),
        "iat": int((now - timedelta(hours=2)).timestamp()),
        "exp": int((now - timedelta(hours=1)).timestamp()),
    }
    return jwt.encode(payload, app.config["APP_JWT_SECRET"], algorithm="HS256")


# ---------------- authentication / authorization ----------------

def test_transcribe_requires_auth(client):
    assert client.post(TRANSCRIBE, json=_good_audio_body()).status_code == 401


def test_synthesize_requires_auth(client):
    assert client.post(SYNTHESIZE, json={"text": "hi"}).status_code == 401


def test_invalid_token_is_401(client, user):
    r = client.post(TRANSCRIBE, json=_good_audio_body(), headers={"Authorization": "Bearer not-a-jwt"})
    assert r.status_code == 401


def test_expired_token_is_401(client, app, user):
    headers = {"Authorization": f"Bearer {_expired_token(app, user)}"}
    r = client.post(SYNTHESIZE, json={"text": "hi"}, headers=headers)
    assert r.status_code == 401


# ---------------- transcribe: validation ----------------

def test_transcribe_wrong_content_type_is_400(client, user, auth_headers):
    r = client.post(TRANSCRIBE, data="not json", headers=auth_headers(user))
    assert r.status_code == 400
    assert r.get_json()["error"] == "validation_error"


def test_transcribe_malformed_json_is_400(client, user, auth_headers):
    r = client.post(TRANSCRIBE, data="{bad json", content_type="application/json", headers=auth_headers(user))
    assert r.status_code == 400
    assert r.get_json()["error"] == "validation_error"


def test_transcribe_missing_body_is_400(client, user, auth_headers):
    r = client.post(TRANSCRIBE, json={}, headers=auth_headers(user))
    assert r.status_code == 400
    assert "audio_base64" in r.get_json()["message"]


def test_transcribe_missing_audio_is_400(client, user, auth_headers):
    r = client.post(TRANSCRIBE, json={"encoding": "LINEAR16", "sample_rate_hz": 16000}, headers=auth_headers(user))
    assert r.status_code == 400


def test_transcribe_invalid_base64_is_400(client, user, auth_headers):
    r = client.post(TRANSCRIBE, json=_good_audio_body(audio_base64="!!!not base64!!!"), headers=auth_headers(user))
    assert r.status_code == 400
    assert "base64" in r.get_json()["message"].lower()


def test_transcribe_missing_encoding_is_400(client, user, auth_headers):
    r = client.post(TRANSCRIBE, json={"audio_base64": _b64(b"abc"), "sample_rate_hz": 16000}, headers=auth_headers(user))
    assert r.status_code == 400


def test_transcribe_unsupported_encoding_is_400(client, user, auth_headers):
    r = client.post(TRANSCRIBE, json=_good_audio_body(encoding="MP3"), headers=auth_headers(user))
    assert r.status_code == 400
    assert "encoding" in r.get_json()["message"].lower()


def test_transcribe_missing_sample_rate_is_400(client, user, auth_headers):
    r = client.post(TRANSCRIBE, json={"audio_base64": _b64(b"abc"), "encoding": "LINEAR16"}, headers=auth_headers(user))
    assert r.status_code == 400


@pytest.mark.parametrize("rate", [0, -1, "16000", 16000.5, True])
def test_transcribe_bad_sample_rate_is_400(client, user, auth_headers, rate):
    r = client.post(TRANSCRIBE, json=_good_audio_body(sample_rate_hz=rate), headers=auth_headers(user))
    assert r.status_code == 400


def test_transcribe_decoded_audio_over_limit_is_413(client, user, auth_headers, app):
    app.config["VOICE_MAX_AUDIO_BYTES"] = 8  # tiny cap so we needn't build 10MB
    r = client.post(TRANSCRIBE, json=_good_audio_body(audio_base64=_b64(b"x" * 64)), headers=auth_headers(user))
    assert r.status_code == 413
    assert r.get_json()["error"] == "payload_too_large"


# ---------------- transcribe: happy paths (stub) ----------------

def test_transcribe_returns_stub_text(client, user, auth_headers):
    r = client.post(TRANSCRIBE, json=_good_audio_body(), headers=auth_headers(user))
    assert r.status_code == 200
    assert r.get_json() == {"text": "[stub transcription]"}
    assert r.headers.get("X-Request-Id")  # request id exposed on the header


def test_transcribe_silent_audio_returns_empty_text_200(client, user, auth_headers):
    r = client.post(TRANSCRIBE, json=_good_audio_body(audio_base64=_b64(b"\x00\x00\x00\x00")), headers=auth_headers(user))
    assert r.status_code == 200
    assert r.get_json() == {"text": ""}  # silence is NOT an error


# ---------------- synthesize: validation + happy paths ----------------

def test_synthesize_missing_text_is_400(client, user, auth_headers):
    r = client.post(SYNTHESIZE, json={}, headers=auth_headers(user))
    assert r.status_code == 400
    assert r.get_json()["error"] == "validation_error"


def test_synthesize_whitespace_text_is_400(client, user, auth_headers):
    r = client.post(SYNTHESIZE, json={"text": "   "}, headers=auth_headers(user))
    assert r.status_code == 400


def test_synthesize_text_at_limit_ok(client, user, auth_headers):
    r = client.post(SYNTHESIZE, json={"text": "a" * 5000}, headers=auth_headers(user))
    assert r.status_code == 200


def test_synthesize_text_over_limit_is_400(client, user, auth_headers):
    r = client.post(SYNTHESIZE, json={"text": "a" * 5001}, headers=auth_headers(user))
    assert r.status_code == 400
    assert "5000" in r.get_json()["message"]


def test_synthesize_returns_base64_audio(client, user, auth_headers):
    r = client.post(SYNTHESIZE, json={"text": "hello"}, headers=auth_headers(user))
    assert r.status_code == 200
    body = r.get_json()
    assert body["mime_type"] == "audio/mpeg"
    assert base64.b64decode(body["audio_base64"])  # round-trips to real bytes
    assert r.headers.get("X-Request-Id")
    assert "request_id" not in body  # success body stays exactly per spec


# ---------------- error-body contract ----------------

def test_error_body_has_request_id_and_no_stack_trace(client, user, auth_headers):
    r = client.post(SYNTHESIZE, json={}, headers=auth_headers(user))
    body = r.get_json()
    assert set(body) == {"error", "message", "request_id"}
    assert body["request_id"] == r.headers.get("X-Request-Id")
    assert "Traceback" not in body["message"]


# ---------------- provider selection ----------------

def test_default_provider_is_stub(app):
    assert isinstance(build_provider(app.config), StubVoiceProvider)


def test_google_provider_selected_when_configured(app):
    app.config["VOICE_PROVIDER"] = "google"
    assert isinstance(build_provider(app.config), GoogleSpeechProvider)


def test_unknown_provider_is_unavailable(app):
    app.config["VOICE_PROVIDER"] = "nope"
    with pytest.raises(VoiceUnavailableError):
        build_provider(app.config)


# ---------------- degraded provider paths (mapped to HTTP) ----------------

class _RaisingProvider(VoiceProvider):
    name = "raise"

    def __init__(self, exc):
        self._exc = exc

    def transcribe(self, audio, *, encoding, sample_rate_hz):
        raise self._exc

    def synthesize(self, text):
        raise self._exc


def _patch_provider(monkeypatch, provider):
    monkeypatch.setattr(voice_api.voice_service, "build_provider", lambda cfg, **kw: provider)


def test_credentials_missing_returns_503_not_500(client, user, auth_headers, monkeypatch):
    _patch_provider(monkeypatch, _RaisingProvider(VoiceUnavailableError("no creds")))
    r = client.post(TRANSCRIBE, json=_good_audio_body(), headers=auth_headers(user))
    assert r.status_code == 503
    assert r.get_json()["error"] == "voice_unavailable"


def test_timeout_returns_504(client, user, auth_headers, monkeypatch):
    _patch_provider(monkeypatch, _RaisingProvider(VoiceTimeoutError("slow")))
    r = client.post(SYNTHESIZE, json={"text": "hi"}, headers=auth_headers(user))
    assert r.status_code == 504
    assert r.get_json()["error"] == "voice_timeout"


def test_upstream_error_returns_502(client, user, auth_headers, monkeypatch):
    _patch_provider(monkeypatch, _RaisingProvider(VoiceUpstreamError("boom")))
    r = client.post(TRANSCRIBE, json=_good_audio_body(), headers=auth_headers(user))
    assert r.status_code == 502
    assert r.get_json()["error"] == "voice_upstream_error"


# ---------------- Google provider unit tests (injected seams, no SDK) ----------------

def test_google_provider_missing_credentials_is_unavailable():
    prov = GoogleSpeechProvider({"VOICE_PROVIDER": "google"})  # no GOOGLE_SPEECH_CREDENTIALS
    with pytest.raises(VoiceUnavailableError):
        prov.transcribe(b"abc", encoding="LINEAR16", sample_rate_hz=16000)


def test_google_provider_transcribes_via_injected_seam():
    cfg = {"GOOGLE_SPEECH_CREDENTIALS": "/creds.json"}
    prov = GoogleSpeechProvider(cfg, recognize_fn=lambda audio, enc, rate, timeout: "hello world")
    assert prov.transcribe(b"abc", encoding="LINEAR16", sample_rate_hz=16000) == "hello world"


def test_google_provider_synthesizes_via_injected_seam():
    cfg = {"GOOGLE_SPEECH_CREDENTIALS": "/creds.json"}
    prov = GoogleSpeechProvider(cfg, synthesize_fn=lambda text, timeout: SynthesisResult(b"MP3", "audio/mpeg"))
    out = prov.synthesize("hi")
    assert out.audio == b"MP3" and out.mime_type == "audio/mpeg"


def test_google_provider_maps_timeout_to_voice_timeout():
    def boom(*a):
        raise TimeoutError("deadline exceeded")

    prov = GoogleSpeechProvider({"GOOGLE_SPEECH_CREDENTIALS": "/c"}, recognize_fn=boom)
    with pytest.raises(VoiceTimeoutError):
        prov.transcribe(b"abc", encoding="LINEAR16", sample_rate_hz=16000)


def test_google_provider_maps_generic_error_to_upstream():
    def boom(*a):
        raise RuntimeError("google exploded")

    prov = GoogleSpeechProvider({"GOOGLE_SPEECH_CREDENTIALS": "/c"}, synthesize_fn=boom)
    with pytest.raises(VoiceUpstreamError):
        prov.synthesize("hi")


def test_google_provider_open_circuit_is_unavailable():
    breaker = CircuitBreaker(fail_max=1, reset_timeout=60.0, name="test")

    def boom(*a):
        raise RuntimeError("fail")

    prov = GoogleSpeechProvider({"GOOGLE_SPEECH_CREDENTIALS": "/c"}, recognize_fn=boom, breaker=breaker)
    # First call trips the breaker (mapped to upstream error)...
    with pytest.raises(VoiceUpstreamError):
        prov.transcribe(b"a", encoding="LINEAR16", sample_rate_hz=16000)
    # ...the next call is short-circuited -> controlled unavailable (503).
    with pytest.raises(VoiceUnavailableError):
        prov.transcribe(b"a", encoding="LINEAR16", sample_rate_hz=16000)


def test_google_provider_missing_sdk_is_unavailable():
    """With creds present but the optional SDK not installed, the default seam
    raises a controlled 503 rather than crashing (import happens in-call)."""
    prov = GoogleSpeechProvider({"GOOGLE_SPEECH_CREDENTIALS": "/c"})  # uses the real _default_recognize
    with pytest.raises(VoiceUnavailableError):
        prov.transcribe(b"abc", encoding="LINEAR16", sample_rate_hz=16000)


# ---------------- blueprint registration ----------------

def test_voice_routes_are_registered(app):
    rules = {r.rule for r in app.url_map.iter_rules()}
    assert TRANSCRIBE in rules and SYNTHESIZE in rules
