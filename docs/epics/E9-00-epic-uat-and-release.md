# E9 — UAT and Release  ·  Epic

> **Epic** · Priority **P0** · Due **2026-08-29** · GitLab [#10](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/10)  
> **Branch for this epic:** `feature/E9-uat-and-release`  
> **Stories:** 1 · **Status:** ⬜ Todo

## Stories in this epic

| Order | Ticket | Priority | Due | Week | Status | File |
|-------|--------|----------|-----|------|--------|------|
| 1 | **US-E9-API-1** Deploy to Lucy hosting and bugfix support [#36](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/36) | P0 | 2026-08-29 | W8 | ⬜ | [E9-01-deploy-to-lucy-hosting-and-bugfix-support.md](E9-01-deploy-to-lucy-hosting-and-bugfix-support.md) |

---

## Epic E9: UAT and Release

Release gate for all of Phase 2 (E0–E8): turns the completed backlog into a stable, deployed API that Lucy's W8 UAT cohort can actually test. No new product features — env hardening, `/api/health` pre-flight, full pytest suite as release gate, and W8 bugfix capacity.

### Child stories (talo-apis)
| IID | Title | Priority | Week |
|-----|-------|----------|------|
| #36 | [US-E9-API-1] Deploy to Lucy hosting and bugfix support | P0 | W8 |

Cross-repo: companion epic `talo-native#10` tracks mobile-side UAT/release (TestFlight + Play internal testing).

### Exit criteria (Success Metrics)
- [ ] Calendar connect rate ≥80% by W8
- [ ] Daily Brief load <3s P95 on 4G
- [ ] Suggestion engagement ≥30%
- [ ] UAT: 100% P0 stories pass acceptance testing
- [ ] Crash-free sessions ≥99% during W8

### Epic DoD
- [ ] `talo-apis#36` closed, env checklist documented, `/api/health` clean
- [ ] Full W8 UAT plan executed with zero P0 bugs
- [ ] Rollback runbook rehearsed
- [ ] `talo-native#10` also closed

---
_Epic parent for E9. Child user stories link via relates_to._

