# E5 — Trust and Activity Log  ·  Epic

> **Epic** · Priority **P1** · Due **2026-08-08** · GitLab [#6](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/6)  
> **Branch for this epic:** `feature/E5-trust-and-activity-log`  
> **Stories:** 1 · **Status:** ⬜ Todo

## Stories in this epic

| Order | Ticket | Priority | Due | Week | Status | File |
|-------|--------|----------|-----|------|--------|------|
| 1 | **US-E5-API-1** Product activity log API [#30](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/30) | P1 | 2026-08-08 | W5 | ⬜ | [E5-01-product-activity-log-api.md](E5-01-product-activity-log-api.md) |

---

## Epic: Trust and Activity Log

TALO's unique selling proposition is "write-safe automation that only acts after explicit user approval" — but that promise only builds trust if users can actually see what TALO did on their behalf. Per Feature Specification 6 (Activity Log): "As a user, I want to see approved writes and suggestion outcomes so that I trust what TALO did." This epic delivers the API side of that: a product-facing activity log, distinct from the existing internal `AuditLog` (`backend/app/models/audit_log.py`), that records approved chat writes and suggestion accept/complete outcomes for the user to review.

This is a Phase 2 (P1) epic targeted for W5 (deadline 2026-08-08), depending on the suggestion lifecycle work in Epic E4 (`US-E4-API-1`, `talo-apis#25`) for suggestion outcome linkage.

### Child stories (talo-apis)

| IID | Title | Priority | Week |
|-----|-------|----------|------|
| #30 | [US-E5-API-1] Product activity log API | P1 | W5 |

See also talo-native#6 for the native-side stories in this epic.

### Epic-level Definition of Done
- [ ] `US-E5-API-1` (`talo-apis#30`) merged: `activity_log` model created, `GET /api/activity` live, user-scoped, paginated, documented in `API_DOCUMENTATION.md`
- [ ] New `ActivityLog` model kept clearly distinct from the existing internal `AuditLog` model in code and docs — no conflation
- [ ] Approved chat writes and suggestion accept/complete outcomes are recorded; read-only chat queries are not
- [ ] No P0/P1 bugs open across the epic's stories
- [ ] Native side (`talo-native#6`) can consume the `GET /api/activity` contract without backend changes

