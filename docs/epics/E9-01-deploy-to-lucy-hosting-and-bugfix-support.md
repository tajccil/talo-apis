# US-E9-API-1 · Deploy to Lucy hosting and bugfix support

> **Epic:** [E9 — UAT and Release](E9-00-epic-uat-and-release.md) · Priority **P0** · Due **2026-08-29**  
> **Milestone:** Phase 2 — W8 UAT · GitLab [#36](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/36)  
> **Branch:** `feature/E9-uat-and-release`  
> **Status:** ⬜ Todo

#### User story
**AS A** team
**I WANT** stable API in Lucy environment
**SO THAT** UAT can run

#### Acceptance criteria
- Given W8 when critical bugs fixed then API stable for cohort
- Given env checklist when deployed then documented

#### Context
W8 release gate for the whole Phase 2 backlog (E0–E8): get `talo-apis` running stably wherever Lucy hosts it, document env vars, and burn down P0/P1 UAT bugs. Deployment/bugfix work, not new features.

#### Current codebase state
- Deploy-ready: `backend/Dockerfile` (python:3.12-slim, gunicorn), `backend/entrypoint.sh`, `docker-compose.prod.yml` (Caddy+backend+Mongo) — self-host tooling, not confirmed as Lucy's actual platform.
- **Lucy's hosting platform is UNKNOWN** (Risks: "Lucy hosting unknown stack"; blocked on "Lucy deployment access"). Confirm with Lucy, don't invent a target.
- `Config.missing_required()` checks only 4 Google OAuth vars; will under-report once Microsoft/Apple/Stripe/FCM vars exist.
- `/api/health` (`app/__init__.py`) exposes `status` + flags — the deploy smoke test.

#### Scope
- In: env checklist, `/api/health` pre-flight gate, deploy runbook, W8 bugfix support, rollback runbook.
- Out: choosing the hosting platform, new product features.

#### Technical approach
- Env checklist (cross-check via `Config.missing_required()`/`/api/health`): core (`MONGODB_URI`, `SECRET_KEY`, `APP_JWT_SECRET`, `SESSION_COOKIE_SECURE=true`, `FRONTEND_URL`); Google (`GOOGLE_OAUTH_CLIENT_ID/SECRET`, `GOOGLE_OAUTH_REDIRECT_URI`, `GOOGLE_TOKEN_ENCRYPTION_KEY`, `GOOGLE_MAPS_API_KEY`, `GEMINI_API_KEY`); added by E1–E8: Microsoft Entra, Apple Sign-In, Stripe, FCM/APNs creds.
- Extend `missing_required()` for each new var as its story lands.
- Build via existing `Dockerfile`/`entrypoint.sh`; reuse `docker-compose.prod.yml` if compatible with Lucy's platform, else translate the vars.
- Deploy step calls `GET /api/health`, fails if not `status: ok`.

#### Test plan
- Full `pytest` suite (`backend/tests/`, mongomock) green as pre-deploy gate.
- W8 UAT checklist against the deployed env:
  - [ ] Signup → onboarding → Google calendar → Daily Brief shows events
  - [ ] Chat weather/places/calendar, no unapproved writes
  - [ ] Suggestion dismiss/snooze/accept/open-in-chat transitions
  - [ ] iOS EventKit sync on app open
  - [ ] Push capped 2/day, quiet hours 21:00–07:00
  - [ ] Paywall toggles OFF → no gate

#### Manual verification
```bash
curl https://<lucy-host>/api/health   # status: "ok"
```
Then walk the UAT checklist above against the deployed URL with a real account.

#### Definition of done
- Env checklist documented; every var confirmed set on deploy
- `/api/health` clean; full pytest suite green; zero P0 bugs at end of W8
- Rollback rehearsed: flip `PAYWALL_NUDGE_ENABLED`/`PAYWALL_HARD_BLOCK_ENABLED`/suggestion kill switch via env+restart (no deploy); redeploy previous image on regression (Mongo collections additive)

#### Dependencies
- Lucy deployment access (credential blocker — escalate if not granted by W7)
- All P0/P1 stories across E0–E8 must be substantially complete before W8

#### Details
| Field | Value |
|-------|-------|
| Epic | E9 — UAT and Release |
| Repo | talo-apis |
| Week | W8 |
| Deadline | 2026-08-29 |
| Phase 2 features | all |
| Dependencies | Lucy deployment access |
| Deliverables | deployment; env checklist |

#### Development workflow (CAT 10)
- Branch: `feature/<issue-iid>-<short-slug>` (use GitLab issue IID after creation)
- MR target: `stage` (requires approver review per CortexCraft CI/CD standard)
- Definition of done: all acceptance criteria pass; no P0/P1 bugs

#### Standards applicable
- [ ] CAT 15 (API)

---
_Assigned by **tajccil** per Phase 2 plan. Source: `talo/epics-and-stories.csv`._

---

## Definition of Done (local workflow)

- [ ] Implementation complete
- [ ] All acceptance criteria above verified
- [ ] Tests written and passing (all test cases green)
- [ ] Committed on branch `feature/E9-uat-and-release` and pushed to GitLab
- [ ] Ticket [#36](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/36) status updated

