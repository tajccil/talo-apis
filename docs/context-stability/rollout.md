# Context stability — rollout, rollback, LinkedIn, ops

## Feature flags

| Flag | Default | Purpose |
|------|---------|---------|
| `CONTEXT_AWARE_TOOL_ROUTING_V2` | `false` | Dual-write typed state + classifier logging + email/calendar cache follow-ups wiring |
| `CONTEXT_ROUTING_SHADOW` | `false` | Log classifier vs legacy route; **does not** execute an alternate tool path |

Enable in **taj-dev** via `backend/.env` (never flip prod until acceptance green).

## Rollout procedure (documented — no Grafana required)

1. **Local / CI** — focused pytest suites green (`test_follow_up_classifier`,
   `test_email_calendar_bridge`, `test_conversation_state`,
   `test_email_analytical_followup`, calendar follow-up tests).
2. **taj-dev** (`talo-apis-taj-dev`, `:5002`) — set
   `CONTEXT_AWARE_TOOL_ROUTING_V2=true` and optionally
   `CONTEXT_ROUTING_SHADOW=true`; recreate backend only.
3. **Shadow watch (1–3 days)** — grep container logs:
   - `context_routing_shadow`
   - `context_metric name=context.reuse`
   - `context_metric name=context.clarification`
   - `tool_decision`
4. **Promote** — leave V2 on in taj-dev; turn off shadow once agree rate looks
   stable; then plan prod enable behind the same env flag.
5. **% rollout** — if edge proxy / multi-instance later supports sticky % by
   user hash, document the split there. Until then: **all-or-nothing per
   environment** via the env flag (honest constraint).

## Rollback

1. Set `CONTEXT_AWARE_TOOL_ROUTING_V2=false` (and shadow off).
2. Recreate/restart API processes.
3. Legacy `email_context` / `calendar_context` remain source of truth.
4. No OAuth token invalidation; no DB migration required to roll back.

## Observability (log-based)

| Signal | Log marker |
|--------|------------|
| Context reuse | `context_metric name=context.reuse` |
| Email→calendar bridge | `context_metric name=context.email_to_calendar` |
| Clarification | `context_metric name=context.clarification` |
| Routing decision | `tool_decision intent=` |
| Shadow compare | `context_routing_shadow classifier=` |

**Dashboard procedure (not a shipped Grafana board):** configure your log
platform (Loki/CloudWatch/etc.) to count those markers per hour; alert if
`context.reuse` drops sharply after enable or if Gmail searches containing
literal phrases like `the emails you listed` spike.

## LinkedIn (not a first-class connector)

There is **no LinkedIn API integration**. Notifications appear as **Gmail**
messages (transport=Gmail, category ≈ LinkedIn via sender/domain heuristics in
`read_response.classify_automated`). Product behaviour:

- Treat as email list items for analysis / refinement (“ignore LinkedIn”).
- Never route “check LinkedIn” to a fake LinkedIn tool.
- Explicit “switch to LinkedIn” is **not** an integration switch — clarify that
  only Gmail-borne LinkedIn mail is available, or run a Gmail filter.

## Email → calendar

When the user selects/references an email and asks to add a deadline/meeting:

1. Resolve the source email (clarify if ambiguous).
2. Seed `create_calendar_event` with **subject → title** only.
3. **Do not invent** start date/time/attendees from the subject.
4. Ask for missing day/time via existing HITL collect → confirm path.
5. Preserve `source_email` / `source_email_id` on `calendar_context` / collected.

## Release acceptance checklist

- [ ] Analytical email follow-ups reuse cache (no junk Gmail keyword search)
- [ ] Ordinal/sender open uses `message_id` when needed
- [ ] New retrieval criteria still search
- [ ] Email→calendar asks for missing time; keeps source link
- [ ] Calendar list analysis uses `last_search_results` when sufficient
- [ ] Contact ambiguity returns numbered clarification (no silent pick)
- [ ] Correction restores email list (“I meant the emails”)
- [ ] Show-more is honest about displayed vs total (no fake pageToken without connector support)
- [ ] Flag off restores pre-V2 path
- [ ] Shadow logs appear when enabled
- [ ] Existing gmail/calendar/HITL pytest suites green
- [ ] taj-dev recreated; prod (`/mnt/storage4tb`) untouched

## Show-more / pagination honesty

Connector `pageToken` fetch for Gmail “next page” is **not** implemented without
changing connector behaviour. Current behaviour: honest copy that analysis
covers the **displayed** subset and total when known. Full page-token pagination
remains deferred pending product decision (would touch Gmail connector).
