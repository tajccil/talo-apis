# E7 — Notifications and Paywall  ·  Epic

> **Epic** · Priority **P1** · Due **2026-08-22** · GitLab [#8](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/8)  
> **Branch for this epic:** `feature/E7-notifications-and-paywall`  
> **Stories:** 2 · **Status:** ⬜ Todo

## Stories in this epic

| Order | Ticket | Priority | Due | Week | Status | File |
|-------|--------|----------|-----|------|--------|------|
| 1 | **US-E7-API-1** Hybrid push service and device registry [#32](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/32) | P1 | 2026-08-15 | W6 | ⬜ | [E7-01-hybrid-push-service-and-device-registry.md](E7-01-hybrid-push-service-and-device-registry.md) |
| 2 | **US-E7-API-2** Stripe billing and day-7 paywall flags [#33](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/33) | P2 | 2026-08-22 | W7 | ⬜ | [E7-02-stripe-billing-and-day-7-paywall-flags.md](E7-02-stripe-billing-and-day-7-paywall-flags.md) |

---

Epic E7 covers TALO's post-MVP engagement and monetisation infrastructure: proactive push notifications (Feature 7) that surface Daily Brief, travel, and gift reminders without spamming the user, and a Stripe-backed day-7 paywall (Feature 8) with soft-nudge and hard-block toggles so the product owner can turn on monetisation whenever she decides. Push is P1 (part of the Phase 2 build alongside the suggestion engine and activity log); the paywall is explicitly P2 and lower-confidence per the Risks & Mitigations table ("Paywall scope uncertainty ... Mitigation: P2 priority; toggles OFF for UAT") — the mechanism must be built end-to-end (including a working Stripe test-mode checkout and idempotent webhook handling) but must never gate the August UAT cohort unless the product owner explicitly enables `PAYWALL_NUDGE_ENABLED` or `PAYWALL_HARD_BLOCK_ENABLED`. Both stories are blocked on external credentials/access called out in the Credential Blockers table: Lucy hosting + FCM/APNs for push (needed by W6), Stripe test keys for billing (needed by W7).

## Child stories (talo-apis)

| IID | Title | Priority | Week |
|-----|-------|----------|------|
| #32 | [US-E7-API-1] Hybrid push service and device registry | P1 | W6 |
| #33 | [US-E7-API-2] Stripe billing and day-7 paywall flags | P2 | W7 |

See also `talo-native#8` for the native-side stories in this epic (push permissions/quiet hours and the paywall screen).

## Epic-level definition of done
- [ ] `#32` and `#33` both closed with passing tests and `API_DOCUMENTATION.md` entries for their new endpoints
- [ ] Push notifications respect the 2/day cap and 21:00–07:00 device-local quiet hours end to end (server + native)
- [ ] `PAYWALL_NUDGE_ENABLED` and `PAYWALL_HARD_BLOCK_ENABLED` confirmed OFF by default and verified not to gate any user before UAT (per the Rollback Plan and UAT Plan item 6)
- [ ] Stripe test-mode checkout verified end to end, with idempotent checkout (`Idempotency-Key`) and webhook handling
- [ ] No P0/P1 bugs open on either child story

