# US-E6-API-1 · Google STT and TTS endpoints

> **Epic:** [E6 — Voice STT and TTS](E6-00-epic-voice-stt-and-tts.md) · Priority **P1** · Due **2026-08-15**  
> **Milestone:** Phase 2 — W6 Push + Voice + Terms · GitLab [#31](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/31)  
> **Branch:** `feature/E6-voice-stt-and-tts`  
> **Status:** ⬜ Todo

#### User story
**AS A** user
**I WANT** voice input and optional read-back
**SO THAT** hands-free chat

#### Acceptance criteria
- Given audio when POST /api/voice/transcribe then text returned
- Given text when POST /api/voice/synthesize then audio returned
- Given Google STT/TTS credentials missing then both endpoints return 503 with a structured error, not a 500 crash

#### Context
Epic E6 enabler. Native (`talo-native#28`) already does on-device STT via `expo-speech-recognition` and does **not** call `/api/voice/transcribe` — it's a documented capability with no live consumer yet. `/api/voice/synthesize` is what native actually needs, for optional TTS read-back.

#### Current codebase state
- No `app/api/voice.py` blueprint or `app/integrations/google/speech_connector.py` yet — follow the existing `integrations/google/` connector pattern (`calendar_connector.py`, `maps_connector.py`, shared `auth.py`/`registry.py`).
- **Blocked on Google STT/TTS credentials.** Fallback: build against `google-cloud-speech`/`google-cloud-texttospeech` behind a mockable interface; surface missing creds via `Config.missing_required()` like other Google integrations.

#### Scope
- In: `POST /api/voice/transcribe` (audio in, text out), `POST /api/voice/synthesize` (text in, audio out).
- Out: streaming/real-time recognition, diarization, multi-language selection (fixed `en-US`), any native wiring for `/transcribe` (unused today).

#### Technical approach
- `app/api/voice.py` → `voice_bp` at `/api/voice`, registered in `app/__init__.py::_register_blueprints`; both routes `@login_required`.
- `POST /transcribe`: body `{"audio_base64","encoding":"LINEAR16","sample_rate_hz":16000}` → `speech_connector.transcribe(...)` → `{"text": "..."}`. Empty/silent audio → 200 `{"text": ""}`, not an error.
- `POST /synthesize`: body `{"text"}` (max 5000 chars, matches Google TTS input cap) → `speech_connector.synthesize(...)` → `{"audio_base64", "mime_type": "audio/mpeg"}`.
- Validate payload size (audio ≤10MB decoded) before calling upstream — 400 on violation.
- Wrap outbound Google calls with 10s timeout + circuit breaker per NFR (mirror `maps_connector.py`/`weather_connector.py` pattern; add shared helper in `integrations/core/` if none exists yet).
- Missing creds → 503 `{"error": "voice_unavailable", "message": "...", "request_id": "..."}`.

#### Test plan
`backend/tests/test_voice_api.py`, mocking `speech_connector`: `test_transcribe_requires_auth`, `test_transcribe_returns_text`, `test_transcribe_missing_or_oversized_audio_400`, `test_synthesize_returns_audio`, `test_synthesize_text_too_long_400`, `test_voice_endpoints_503_when_credentials_missing`.

#### Manual verification
```bash
curl -H "Authorization: Bearer $TOKEN" -X POST localhost:5000/api/voice/synthesize -d '{"text":"hi"}' -H "Content-Type: application/json"
curl -X POST localhost:5000/api/voice/transcribe -d '{"audio_base64":"..."}'  # no auth -> 401
```

#### Details
| Field | Value |
|-------|-------|
| Epic | E6 — Voice STT and TTS |
| Repo | talo-apis |
| Week | W6 |
| Deadline | 2026-08-15 |
| Phase 2 features | enabler |
| Dependencies | Google STT TTS credentials |
| Deliverables | POST /api/voice/transcribe; /api/voice/synthesize |

#### Development workflow (CAT 10)
- Branch: `feature/<issue-iid>-<short-slug>` (use GitLab issue IID after creation)
- MR target: `stage` (requires approver review per CortexCraft CI/CD standard)
- Definition of done: all acceptance criteria pass; no P0/P1 bugs

#### Standards applicable
- [ ] CAT 15 (API)

#### Dependencies
- Blocked by: Google STT/TTS credentials (Lucy)
- Consumed by: `talo-native#28` (synthesize only; transcribe has no consumer yet)

---
_Assigned by **tajccil** per Phase 2 plan. Source: `talo/epics-and-stories.csv`._

---

## Definition of Done (local workflow)

- [ ] Implementation complete
- [ ] All acceptance criteria above verified
- [ ] Tests written and passing (all test cases green)
- [ ] Committed on branch `feature/E6-voice-stt-and-tts` and pushed to GitLab
- [ ] Ticket [#31](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/31) status updated

