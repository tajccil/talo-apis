# US-E6-API-1 — Voice (STT/TTS) Endpoints

Backend scaffolding for speech-to-text and text-to-speech, built **future-ready**
for Google Speech (and other providers) but **not** wired to Google by default.
The product keeps using its existing client-side STT/TTS; these endpoints exist so
a later migration to a server-side provider is a configuration change, not a
rewrite.

- **Scope:** backend only. No frontend/mobile changes.
- **Default provider:** `stub` — deterministic, credential-free, never contacts a
  third party.
- **No Google dependency:** the app starts and every Epic E0–E5 feature works with
  no Google Speech credentials and without the Google client libraries installed.

---

## 1. Architecture

```
HTTP client
   │  POST /api/voice/transcribe | /synthesize   (JSON)
   ▼
app/api/voice.py            ← blueprint: @login_required, validation, request_id,
   │                          error→HTTP mapping. NO provider/business logic.
   │  build_provider(config)
   ▼
app/integrations/voice/service.py   ← maps VOICE_PROVIDER → a VoiceProvider
   │
   ├── stub_provider.StubVoiceProvider        (default; no I/O, no deps)
   └── google.speech_connector.GoogleSpeechProvider  (implemented, inactive)
              │  implements
              ▼
app/integrations/voice/base.VoiceProvider  (ABC: transcribe / synthesize + errors)
```

**Layering rules**

- The API layer talks only to the abstract `VoiceProvider`. It never imports a
  concrete provider, so adding/swapping providers never touches the routes.
- A provider **must** raise the voice error taxonomy (`VoiceUnavailableError`,
  `VoiceUpstreamError`, `VoiceTimeoutError`) rather than leak a provider-specific
  exception. The routes map those to HTTP.
- Providers must be **import-safe**: no optional third-party SDK is imported at
  module load. The Google provider defers `google.cloud.*` imports into the call
  path, so importing it (and booting the app) never requires the SDK.

**Files**

| File | Role |
|---|---|
| `app/integrations/voice/base.py` | `VoiceProvider` ABC, `SynthesisResult`, `SUPPORTED_ENCODINGS`, error taxonomy. |
| `app/integrations/voice/stub_provider.py` | Default deterministic provider. |
| `app/integrations/voice/service.py` | `build_provider(config, override=)` — the one selection point. |
| `app/integrations/google/speech_connector.py` | `GoogleSpeechProvider` — inactive; lazy SDK, breaker + 10s timeout. |
| `app/api/voice.py` | Blueprint `voice_bp` (`/api/voice`). |
| `tests/test_voice_api.py` | Full test suite. |

---

## 2. API contract

### `POST /api/voice/transcribe`

Request (JSON):

```json
{ "audio_base64": "AAECAwQ=", "encoding": "LINEAR16", "sample_rate_hz": 16000 }
```

Success `200`: `{ "text": "..." }` (empty string for silence).

### `POST /api/voice/synthesize`

Request (JSON):

```json
{ "text": "hello" }
```

Success `200`: `{ "audio_base64": "...", "mime_type": "audio/mpeg" }`.

**Both endpoints:** `@login_required`; `X-Request-Id` on every response; error
bodies `{"error","message","request_id"}`.

---

## 3. Configuration

| Env var | Default | Purpose |
|---|---|---|
| `VOICE_PROVIDER` | `stub` | Active provider: `stub` or `google`. Default never calls Google. |
| `GOOGLE_SPEECH_CREDENTIALS` | `""` (→ `GOOGLE_APPLICATION_CREDENTIALS`) | Service-account JSON path for the Google provider (ADC). Only used when `VOICE_PROVIDER=google`. |
| `VOICE_MAX_AUDIO_BYTES` | `10485760` (10 MB) | Max **decoded** audio size on `/transcribe`. |
| `VOICE_MAX_TEXT_CHARS` | `5000` | Max `text` length on `/synthesize`. |
| `VOICE_TIMEOUT_SECONDS` | `10` | Upstream provider timeout (paired with the circuit breaker). |

Note: a global `MAX_CONTENT_LENGTH` (10 MB) also caps the raw request body, so an
oversized request is rejected by Flask (413) before it reaches the handler; the
decoded-size guard above is the provider-facing limit.

---

## 4. Validation rules

**/transcribe**

| Field | Rule | On failure |
|---|---|---|
| content type | must be `application/json` | 400 `validation_error` |
| body | must be a JSON object | 400 |
| `audio_base64` | required, string, valid base64 | 400 |
| decoded audio | ≤ `VOICE_MAX_AUDIO_BYTES` | 413 `payload_too_large` |
| `encoding` | required; in `LINEAR16, FLAC, MULAW, OGG_OPUS, AMR, AMR_WB, WEBM_OPUS` | 400 |
| `sample_rate_hz` | required; positive integer (bool/float/string rejected) | 400 |

**/synthesize**

| Field | Rule | On failure |
|---|---|---|
| content type | `application/json` | 400 |
| `text` | required, string, non-empty after trim | 400 |
| `text` length | ≤ `VOICE_MAX_TEXT_CHARS` (5000 OK, 5001 rejected) | 400 |

---

## 5. Error codes

| Status | `error` | Meaning |
|---|---|---|
| 400 | `validation_error` | Any validation failure above. |
| 401 | `unauthorized` | Missing/invalid/expired session (existing decorator). |
| 413 | `payload_too_large` | Decoded audio over the limit (or raw request over `MAX_CONTENT_LENGTH`). |
| 502 | `voice_upstream_error` | Provider reachable but failed. |
| 503 | `voice_unavailable` | Provider not configured/available (missing creds or SDK, unknown provider, breaker open). **Never 500 for missing credentials.** |
| 504 | `voice_timeout` | Provider timed out. |

---

## 6. Edge cases (and expected behaviour)

| Case | Result |
|---|---|
| Missing auth / invalid token / **expired token** | 401 |
| Missing body / missing field | 400 `validation_error` |
| Wrong content type / malformed JSON | 400 `validation_error` |
| Invalid base64 | 400 |
| Oversized decoded audio (> limit) | 413 |
| Oversized raw request (> `MAX_CONTENT_LENGTH`) | 413 (by Flask) |
| Invalid / unsupported `encoding` | 400 |
| Zero / negative / missing / non-integer `sample_rate_hz` | 400 |
| **Silent / empty audio** | **200 `{"text":""}`** (not an error) |
| Whitespace-only / empty `text` | 400 |
| `text` at 5000 chars | 200 |
| `text` at 5001 chars | 400 |
| `VOICE_PROVIDER=google`, credentials missing | 503 `voice_unavailable` |
| `VOICE_PROVIDER=google`, SDK not installed | 503 `voice_unavailable` |
| Provider timeout | 504 `voice_timeout` |
| Provider upstream failure | 502 `voice_upstream_error` |
| Circuit breaker open (after 3 consecutive failures) | 503 `voice_unavailable` |
| Unknown `VOICE_PROVIDER` value | 503 `voice_unavailable` |

---

## 7. Resilience (Google provider)

Mirrors the shared HTTP-client pattern used by `microsoft/graph_client.py`:

- A shared `CircuitBreaker(fail_max=3, reset_timeout=30s)` per process. Three
  consecutive upstream failures open the circuit for 30s; the next call after
  cooldown is a half-open trial.
- A 10-second timeout (`VOICE_TIMEOUT_SECONDS`) passed to the Google client.
- Every failure is translated to the voice error taxonomy; the API never returns
  a 500 for an expected provider condition.

The stub does no I/O, so it needs neither a breaker nor a timeout.

---

## 8. Test coverage (`tests/test_voice_api.py`)

Authentication (missing/invalid/expired token), all validation branches, base64
and size guards, the `request_id`/header contract, stub happy paths (including
silent→`""`), provider selection (stub default, google when configured, unknown→
unavailable), and — via injected Google seams (no SDK, no network) —
credential-missing (503), timeout (504), upstream (502), circuit-breaker-open
(503), SDK-missing (503), and blueprint registration.

---

## 9. Future migration guide

### Enable Google

1. Install the optional SDKs (they are intentionally **not** in `requirements.txt`):
   ```bash
   pip install google-cloud-speech google-cloud-texttospeech
   ```
   Pin versions compatible with the pinned `google-auth` / `google-api-python-client`.
2. Provide a service account with the Speech-to-Text and Text-to-Speech APIs
   enabled, and point `GOOGLE_SPEECH_CREDENTIALS` (or `GOOGLE_APPLICATION_CREDENTIALS`)
   at its JSON key file.
3. Set `VOICE_PROVIDER=google` and restart.

No API-layer code changes. The Google mapping already lives in
`GoogleSpeechProvider._default_recognize` / `_default_synthesize`.

### Add another provider (Azure / OpenAI Audio / ElevenLabs / custom)

1. Create `app/integrations/<provider>/<name>_provider.py` implementing
   `VoiceProvider` (import its SDK lazily; raise the voice error taxonomy).
2. Add one branch to `service.build_provider` mapping the `VOICE_PROVIDER` value
   to the class.
3. Add config keys for its credentials.

The routes, validation, error contract, and OpenAPI stay unchanged.

---

## 10. Known limitations

- The stub returns a fixed placeholder (`"[stub transcription]"`) and pseudo-audio;
  it is not a real transcriber/synthesizer.
- The Google provider is implemented but exercised only via injected seams in
  tests — no live Google call runs in CI, so the passing suite does not validate
  the real Google mapping or SDK/version compatibility. Validate against a real
  service account before switching production to `google`.
- Provider selection is process-wide via env config; there is no per-request or
  per-user provider override yet.
