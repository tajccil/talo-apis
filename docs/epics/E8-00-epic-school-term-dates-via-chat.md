# E8 — School Term Dates via Chat  ·  Epic

> **Epic** · Priority **P2** · Due **2026-08-22** · GitLab [#9](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/9)  
> **Branch for this epic:** `feature/E8-school-term-dates-via-chat`  
> **Stories:** 2 · **Status:** ⬜ Todo

## Stories in this epic

| Order | Ticket | Priority | Due | Week | Status | File |
|-------|--------|----------|-----|------|--------|------|
| 1 | **US-E8-API-1** Term date extraction and confirm flow [#34](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/34) | P1 | 2026-08-15 | W6 | ⬜ | [E8-01-term-date-extraction-and-confirm-flow.md](E8-01-term-date-extraction-and-confirm-flow.md) |
| 2 | **US-E8-API-2** Term reminders in brief and suggestion rules [#35](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/35) | P2 | 2026-08-22 | W7 | ⬜ | [E8-02-term-reminders-in-brief-and-suggestion-rules.md](E8-02-term-reminders-in-brief-and-suggestion-rules.md) |

---

## Epic: School Term Dates via Chat

Parents juggle school calendars alongside work and family logistics, and term/holiday dates are usually buried in a PDF or photo from the school rather than in any calendar feed. Feature 11 (School Term Dates) lets a parent upload that PDF/photo in chat, have Gemini extract the term dates, confirm (and optionally edit) them before anything is saved, and then see the upcoming dates surfaced back on the Daily Brief and as a proactive suggestion. Per the PM doc this is split into two priorities: the extraction + confirm flow is **P1** (the accuracy-sensitive, user-facing part), while surfacing the dates in the brief/suggestions is **P2** ("Future / Lower confidence" in the MVP Definition) since it depends on the E4 suggestion engine and E3 brief service both existing first. The Risks & Mitigations table calls out "Term-date extraction accuracy: Medium impact/Medium likelihood — mitigated by a mandatory confirm step + manual edit", which is why the confirm-before-save flow is a hard requirement, not a nice-to-have.

### Child stories (talo-apis)

| IID | Title | Priority | Week |
|-----|-------|----------|------|
| #34 | [US-E8-API-1] Term date extraction and confirm flow | P1 | W6 |
| #35 | [US-E8-API-2] Term reminders in brief and suggestion rules | P2 | W7 |

See also talo-native#9 for the native-side stories in this epic.

### Epic-level Definition of Done

- [ ] `#34` and `#35` merged with passing tests
- [ ] Term dates can be uploaded, extracted, confirmed (with edit), saved to `family_members`, and later appear in `GET /api/brief/daily` as `termReminders` and (when upcoming) as a `term_date` suggestion candidate
- [ ] No unconfirmed extraction is ever persisted (mandatory confirm step honored end-to-end)
- [ ] `API_DOCUMENTATION.md` covers every new endpoint introduced by the child stories
- [ ] No P0/P1 bugs open

