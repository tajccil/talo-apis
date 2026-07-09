# E6 — Voice STT and TTS  ·  Epic

> **Epic** · Priority **P1** · Due **2026-08-15** · GitLab [#7](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/7)  
> **Branch for this epic:** `feature/E6-voice-stt-and-tts`  
> **Stories:** 1 · **Status:** ⬜ Todo

## Stories in this epic

| Order | Ticket | Priority | Due | Week | Status | File |
|-------|--------|----------|-----|------|--------|------|
| 1 | **US-E6-API-1** Google STT and TTS endpoints [#31](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/31) | P1 | 2026-08-15 | W6 | ⬜ | [E6-01-google-stt-and-tts-endpoints.md](E6-01-google-stt-and-tts-endpoints.md) |

---

Epic parent for E6 (Voice STT and TTS, Phase 2 / P1, W6). Backend enabler for hands-free chat: server-side Google STT/TTS so native can offer transcription and optional read-back. Native's chat voice mode already does on-device STT independent of this epic; this epic's main deliverable native actually consumes is TTS read-back.

| iid | Title | Priority | Week |
|-----|-------|----------|------|
| 31 | [US-E6-API-1] Google STT and TTS endpoints | P1 | W6 |

See also `talo-native#7`.

## Epic DoD
- [ ] `/api/voice/transcribe` and `/api/voice/synthesize` live, tested, documented in `API_DOCUMENTATION.md`
- [ ] Graceful 503 degradation when Google STT/TTS credentials are absent
- [ ] No P0/P1 bugs open

