# US-E6-API-1 · Google STT and TTS endpoints

> **Ticket:** [E6-01](../epics/E6-01-google-stt-and-tts-endpoints.md) · GitLab [#31](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/31)
> **Epic:** E6 — Voice STT & TTS · **Branch:** `31-us-e6-api-1-google-stt-and-tts-endpoints`
> **Completed:** 2026-07-20 · **Status:** ✅ Done

Two server-side voice endpoints — `POST /api/voice/transcribe` (audio → text) and
`POST /api/voice/synthesize` (text → audio) — built **future-ready** for Google
Cloud Speech but **not** wired to Google by default. The product keeps using its
existing client-side STT/TTS; these endpoints exist so a later migration to a
server-side provider is a configuration change (`VOICE_PROVIDER=google` + creds +
optional SDKs), not a rewrite.

- **Scope:** backend only — no frontend/native changes. Native (`talo-native#28`)
  already does on-device STT via `expo-speech-recognition` and does **not** call
  `/transcribe`; the endpoint that native actually consumes is `/synthesize` for
  optional TTS read-back.
- **Default provider:** `stub` — deterministic, credential-free, never contacts a
  third party.
- **No Google dependency by default:** the app boots and every Epic E0–E5 feature
  works with no Google Speech credentials and without the
  `google-cloud-speech` / `google-cloud-texttospeech` client libraries installed.
- **Zero-regression by design:** all new files (a `voice` integration package, the
  Google connector, the blueprint, the test module) plus a small additive
  `config.py` block and blueprint registration; no existing endpoint, schema, or
  business logic changed.

## The task

Implement US-E6-API-1's acceptance criteria: given audio, `POST /transcribe`
returns text; given text, `POST /synthesize` returns audio; and when Google
STT/TTS credentials are missing, both endpoints return a structured **503**, not a
**500** crash. The ticket was blocked on real Google credentials, so the fallback
brief was to build against `google-cloud-speech` / `google-cloud-texttospeech`
behind a **mockable interface** and surface missing creds as a controlled 503 —
which is exactly the pluggable-provider design below.

## What we found

- No `app/api/voice.py` blueprint and no `app/integrations/google/speech_connector.py`
  existed yet. The existing `integrations/google/` connectors
  (`calendar_connector.py`, `maps_connector.py`) established the connector +
  circuit-breaker pattern to mirror.
- The shared resilience primitive already existed:
  `app/integrations/core/circuit_breaker.py` (`CircuitBreaker` / `CircuitOpenError`),
  used the same way by `microsoft/graph_client.py` (shared per-process breaker,
  `fail_max=3`, `reset_timeout=30s`). The Google voice provider reuses it rather
  than inventing a new one.
- The CAT-15 request/response conventions (`request_id`, `X-Request-Id` header,
  `{"error","message","request_id"}` error bodies) were already used by
  `billing.py`; the voice blueprint follows the same helper shape
  (`_request_id`/`_ok`/`_err`/`_json_body`).
- Auth: the existing `@login_required` decorator from `app/auth/session.py` gives
  401 handling (missing / invalid / expired token) for free.

## How we solved it

A **pluggable-provider** architecture. The API layer talks only to an abstract
`VoiceProvider` and never imports a concrete provider, so adding or swapping a
backend never touches the routes.

```
app/api/voice.py            ← validation, request_id, error→HTTP mapping only
   │  voice_service.build_provider(config)
   ▼
app/integrations/voice/service.py   ← maps VOICE_PROVIDER → a VoiceProvider
   ├── StubVoiceProvider                          (default; no I/O, no deps)
   └── GoogleSpeechProvider (google/speech_connector.py)   (implemented, inactive)
              │ implements
              ▼
app/integrations/voice/base.VoiceProvider  (ABC + SynthesisResult + error taxonomy)
```

**New files**

- `app/integrations/voice/base.py` — the `VoiceProvider` ABC
  (`transcribe(audio, *, encoding, sample_rate_hz) -> str`,
  `synthesize(text) -> SynthesisResult`), the frozen `SynthesisResult`
  (`audio` bytes + `mime_type`, default `audio/mpeg`), the
  `SUPPORTED_ENCODINGS` tuple (`LINEAR16, FLAC, MULAW, OGG_OPUS, AMR, AMR_WB,
  WEBM_OPUS`), and the error taxonomy: `VoiceError` (base),
  `VoiceUnavailableError` (→503), `VoiceUpstreamError` (→502),
  `VoiceTimeoutError` (→504). A provider must raise this taxonomy rather than
  leak a provider-specific exception, and must be **import-safe** (no optional SDK
  imported at module load).
- `app/integrations/voice/stub_provider.py` — `StubVoiceProvider` (`name="stub"`).
  Deterministic and does no I/O (so it needs neither timeout nor breaker):
  `transcribe` returns `""` for empty/all-zero audio (silence) and the obvious
  placeholder `"[stub transcription]"` otherwise; `synthesize` returns
  pseudo-audio (`b"STUBWAV\x00" + text`) with `mime_type="audio/mpeg"`. It is
  explicitly not a real transcriber/synthesizer.
- `app/integrations/voice/service.py` — `build_provider(config, *, override=None)`,
  the **one** selection point. Reads `VOICE_PROVIDER` (default `"stub"`), lower-
  cased/trimmed; `"stub"` → `StubVoiceProvider`; `"google"` → **lazy-imports**
  `GoogleSpeechProvider` (so a typo or the optional SDK never affects the default
  stub path); any unknown value → `raise VoiceUnavailableError` (→503, never a
  500). `override=` is the DI seam for tests.
- `app/integrations/google/speech_connector.py` — `GoogleSpeechProvider`
  (`name="google"`), implemented but inactive by default. Gates on
  `GOOGLE_SPEECH_CREDENTIALS` (fails closed → `VoiceUnavailableError`), wraps both
  calls in the shared `CircuitBreaker(fail_max=3, reset_timeout=30, name=
  "google-speech")` plus a 10s timeout (`VOICE_TIMEOUT_SECONDS`), and maps every
  failure through `_guard` onto the voice taxonomy (`CircuitOpenError`/missing-SDK
  → 503, `TimeoutError` → 504, anything else → 502). The optional
  `google.cloud.speech` / `google.cloud.texttospeech` imports live **inside** the
  `_default_recognize` / `_default_synthesize` seams, so importing the module (and
  booting the app) never requires the SDK; `recognize_fn` / `synthesize_fn` are
  injectable seams for testing without network or SDK.
- `app/api/voice.py` — `voice_bp` (`/api/voice`), both routes `@login_required`.
  `POST /transcribe` validates `audio_base64` (required, valid base64), decoded
  size ≤ `VOICE_MAX_AUDIO_BYTES` (413 otherwise), `encoding` ∈ `SUPPORTED_ENCODINGS`,
  and `sample_rate_hz` (positive int; bool/float/string rejected), then returns
  `{"text": ...}`. `POST /synthesize` validates `text` (non-empty after trim,
  ≤ `VOICE_MAX_TEXT_CHARS`) and returns `{"audio_base64", "mime_type"}`. All
  errors go through `_map_voice_error`, so an expected provider condition is never
  a 500.

**Existing files (additive)**

- `app/config.py` — new voice block: `VOICE_PROVIDER` (default `"stub"`),
  `GOOGLE_SPEECH_CREDENTIALS` (default `""`, falling back to
  `GOOGLE_APPLICATION_CREDENTIALS`), `VOICE_MAX_AUDIO_BYTES`
  (default `10485760`), `VOICE_MAX_TEXT_CHARS` (default `5000`),
  `VOICE_TIMEOUT_SECONDS` (default `10`).
- `app/integrations/voice/__init__.py` — package that re-exports the base symbols;
  imported by no Epic E0–E5 module.
- Blueprint registration for `voice_bp` in the app factory.

## Acceptance criteria — result

- [x] Given audio, `POST /api/voice/transcribe` returns text →
  `test_transcribe_returns_stub_text` (200, `{"text": "[stub transcription]"}`,
  `X-Request-Id` present); silence → `test_transcribe_silent_audio_returns_empty_text_200`
  (200 `{"text": ""}`, not an error).
- [x] Given text, `POST /api/voice/synthesize` returns audio →
  `test_synthesize_returns_base64_audio` (200, `mime_type="audio/mpeg"`,
  base64 that round-trips to real bytes).
- [x] Google credentials missing → structured **503**, not a 500 crash →
  `test_credentials_missing_returns_503_not_500` (endpoint → 503
  `voice_unavailable`) and `test_google_provider_missing_credentials_is_unavailable`
  (the connector raises `VoiceUnavailableError` when `GOOGLE_SPEECH_CREDENTIALS`
  is absent).

Supporting behaviour also proven:

- Auth (401 for missing / invalid / expired token) →
  `test_transcribe_requires_auth`, `test_synthesize_requires_auth`,
  `test_invalid_token_is_401`, `test_expired_token_is_401`.
- Validation branches → `test_transcribe_wrong_content_type_is_400`,
  `test_transcribe_malformed_json_is_400`, `test_transcribe_missing_body_is_400`,
  `test_transcribe_missing_audio_is_400`, `test_transcribe_invalid_base64_is_400`,
  `test_transcribe_missing_encoding_is_400`,
  `test_transcribe_unsupported_encoding_is_400`,
  `test_transcribe_missing_sample_rate_is_400`,
  `test_transcribe_bad_sample_rate_is_400` (parametrized: `0, -1, "16000",
  16000.5, True`), `test_synthesize_missing_text_is_400`,
  `test_synthesize_whitespace_text_is_400`, `test_synthesize_text_at_limit_ok`
  (5000 OK), `test_synthesize_text_over_limit_is_400` (5001 rejected).
- Size guard (413) → `test_transcribe_decoded_audio_over_limit_is_413`.
- Error-body contract → `test_error_body_has_request_id_and_no_stack_trace`
  (body is exactly `{error, message, request_id}`, id matches header, no traceback).
- Provider selection → `test_default_provider_is_stub`,
  `test_google_provider_selected_when_configured`,
  `test_unknown_provider_is_unavailable` (unknown `VOICE_PROVIDER` →
  `VoiceUnavailableError`).
- Degraded-provider → HTTP mapping → `test_timeout_returns_504`,
  `test_upstream_error_returns_502` (via a monkeypatched `build_provider`).
- Google connector unit behaviour (injected seams, no SDK/network) →
  `test_google_provider_transcribes_via_injected_seam`,
  `test_google_provider_synthesizes_via_injected_seam`,
  `test_google_provider_maps_timeout_to_voice_timeout`,
  `test_google_provider_maps_generic_error_to_upstream`,
  `test_google_provider_open_circuit_is_unavailable`,
  `test_google_provider_missing_sdk_is_unavailable`.
- Blueprint registration → `test_voice_routes_are_registered`.

## Tests

`backend/tests/test_voice_api.py` covers auth, every validation branch, the
base64/size guards, the `request_id`/header contract, the stub happy paths, provider
selection (stub default / google when configured / unknown → unavailable), the
degraded-provider → HTTP mapping, and — via injected Google seams (no SDK, no
network) — credentials-missing (503), timeout (504), upstream (502), circuit-breaker-
open (503), and SDK-missing (503). An autouse fixture resets the shared Google
circuit breaker around every test so the suite is order-independent. No real Google
call runs anywhere.

```
pytest tests/test_voice_api.py -p no:cacheprovider -p no:warnings   # 40 passed in 2.19s
```

## Notes / follow-ups

- The **stub** returns a fixed placeholder transcript and pseudo-audio; it proves
  the pipeline end to end but is not a real transcriber/synthesizer.
- The **Google provider** is implemented but exercised only via injected seams in
  tests — no live Google call runs in CI, so the passing suite does not validate
  the real Google mapping or SDK/version compatibility. Validate against a real
  service account before switching production to `google`. The optional SDKs are
  intentionally **not** in `requirements.txt`.
- To go live with Google: `pip install google-cloud-speech
  google-cloud-texttospeech`, point `GOOGLE_SPEECH_CREDENTIALS` (or
  `GOOGLE_APPLICATION_CREDENTIALS`) at the service-account JSON, set
  `VOICE_PROVIDER=google`, restart. No API-layer changes. Adding another provider
  (Azure / OpenAI Audio / ElevenLabs) is one module implementing `VoiceProvider`
  plus one branch in `build_provider`.
- Out of scope (unchanged): streaming/real-time recognition, diarization,
  multi-language selection (fixed `en-US`), and any native wiring for `/transcribe`
  (no live consumer today). Provider selection is process-wide via env config;
  there is no per-request/per-user override yet.
- See `docs/E6-voice-endpoints.md` for the full API contract, validation table,
  error-code table, and migration guide.
