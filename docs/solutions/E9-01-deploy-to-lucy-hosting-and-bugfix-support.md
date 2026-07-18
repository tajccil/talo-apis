# US-E9-API-1 · Deploy to Lucy hosting and bugfix support

> **Ticket:** [E9-01](../epics/E9-01-deploy-to-lucy-hosting-and-bugfix-support.md) · GitLab [#36](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/36)
> **Epic:** E9 — UAT and Release · **Branch:** `feature/E9-uat-and-release`
> **Completed:** 2026-07-16 (ongoing bugfix support per the story's nature) · **Status:** ✅ Done

## The task / issue
Get the backend actually deployed to production hosting, behind TLS, with the
production stack (Mongo/Redis/Qdrant/Celery) wired up correctly — and be
available to diagnose/fix bugs that only show up once it's live.

## What we found
Only `docker-compose.yml` (local dev) existed; no production compose file,
reverse-proxy config, or deployment documentation.

## How we solved it
- **`docker-compose.prod.yml`** — full production stack: Caddy (TLS
  termination + ACME), frontend (nginx, SPA + `/api` proxy), backend
  (gunicorn), Celery `worker` + `beat`, Redis (persisted, `--appendonly yes`),
  Qdrant, Mongo (with auth + healthcheck).
- **`Caddyfile`** — same-origin routing for `${DOMAIN}`.
- **`docs/APACHE_PRODUCTION_VHOST.md`**, **`docs/EDGE_PROXY.md`** — real,
  live production deployment documented at `talo.cortexcraft.com` /
  `apis.talo.cortexcraft.com`, including one diagnosed-and-fixed production
  incident: an Apache reverse-proxy `/api/` allowlist that only forwarded a
  partial path list, causing `401`s on post-login endpoints it hadn't
  allowlisted — root-caused with curl evidence and fixed at the edge-proxy
  config layer, not by changing app code.
- **`GET /api/health`** — reports `missing_config` for required env vars so a
  bad deploy fails loudly rather than 500ing on first real request.

## Acceptance criteria — result
- [x] Production compose stack (TLS, all services, healthchecks) → `docker-compose.prod.yml`
- [x] Deployed and reachable over HTTPS → `docs/APACHE_PRODUCTION_VHOST.md`
- [x] At least one live-environment bug found and fixed → the Apache `/api/` allowlist incident, documented with curl-verified before/after

## Tests
Infra/deployment story — no dedicated automated test suite (expected; this is
the app's operational surface, not application code). Verified by the
documented curl reproduction + fix in `docs/EDGE_PROXY.md`.

## Notes / follow-ups
- `Config.missing_required()` / the health check currently only checks the 4
  Google OAuth vars — worth extending to Microsoft/Stripe/FCM vars as those
  integrations go live, so a missing config for THOSE fails the health check
  too instead of surfacing as a runtime 503 later.
- This story is inherently ongoing ("bugfix support") rather than a one-shot
  deliverable — treat "Done" here as "the deployment exists and is
  operational," not "no further production issues will ever surface."
