# Postman/Newman automation

Black-box automation tests that hit the **real running backend** over HTTP —
complements (doesn't replace) the pytest suite in `backend/tests/`, which
mocks upstreams and exercises unit/edge-case logic the live server can't
safely reproduce (weather timeouts, provider outages, etc.). This layer
answers "does the actual deployed contract hold" — status codes, auth,
envelope shape — the same routes you'd click through in Swagger
(`docs/SWAGGER_TESTING_GUIDE.md`), but repeatable and scriptable.

## Prerequisites

The backend must be up and reachable at the `baseUrl` in the environment
file (default `http://localhost:5000`):

```bash
docker compose up -d backend
```

## Running

```bash
npx newman run postman/talo-api.postman_collection.json \
  -e postman/talo-local.postman_environment.json
```

No global install needed — `npx` fetches Newman on demand. First run per
machine downloads it; installs are cached after that.

To point at a different environment (staging, prod-like), copy
`talo-local.postman_environment.json` to e.g. `talo-staging.postman_environment.json`
and change `baseUrl`.

## Structure

Folders run in the order Newman lists them (numbered prefixes enforce this):

1. **`0 - Pre-auth checks`** — anything asserting "no token → 401" **must**
   run before Setup. Newman keeps a live cookie jar for the whole run, and
   `/api/auth/register` sets an httpOnly session cookie alongside the bearer
   token — if a 401 check runs *after* registration, the request is still
   authenticated via that cookie even with no `Authorization` header, and the
   test silently passes for the wrong reason (or fails confusingly). Keep all
   "unauthenticated" assertions in this folder, ahead of Setup.
2. **`1 - Setup (auth)`** — registers a throwaway user (`{{$randomUUID}}@example.com`,
   fresh every run) and saves the returned token to the environment as
   `{{token}}`. Every other folder depends on this running first.
3. **`2 - E3 - Daily Brief`** and onward — one folder per epic/feature area.

## Adding the next epic

When you start on E1, E2, E4, etc.:

1. Add a new top-level folder, e.g. `"3 - E1 - Auth and Calendar Foundation"`
   (keep the numeric prefix so ordering stays deterministic).
2. Reuse `{{baseUrl}}` and `{{token}}` — Setup already ran.
3. Write requests + `pm.test(...)` assertions the same way: status code,
   then key error/body shape checks. Cross-check expected fields against the
   relevant section of `API_DOCUMENTATION.md` before hardcoding an expected
   envelope — that file is the source of truth for response shape, not this
   README.
4. Re-run the whole collection (`npx newman run ...`) — it should stay green
   end to end, one command, no manual clicking.

## What this does *not* cover

Scenarios needing a faked upstream failure (weather API down, calendar
provider outage, slow-provider timeout) can't be triggered against a live
server on demand — those live in `backend/tests/test_brief_*.py` (mocked
connectors) and `docs/E3-daily-brief-verification-report.md` (manual matrix).
This collection sticks to what's true of the real deployed contract: auth,
validation, and response shape.
