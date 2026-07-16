# Async job queue — moving LLM work off the HTTP workers

## Why this exists

Gemini/LLM calls used to run **inside** the Gunicorn request threads. Each blocks
up to `LLM_TIMEOUT_SECONDS` (20s), and streaming chat held a thread for the whole
response. With only `WEB_CONCURRENCY × WEB_THREADS` slots (2×4 = 8 by default), a
burst of concurrent LLM work exhausts the pool and the edge proxy returns
**502 Bad Gateway**.

This change offloads that work to a separate **Celery worker pool** backed by
**Redis**, with a hard cap on concurrent Gemini calls. The HTTP tier enqueues and
returns; the worker does the blocking work; progress streams back over Redis
pub/sub. If Redis is unavailable the system **degrades to inline execution**, so
nothing breaks where Redis isn't deployed yet.

```
browser ─▶ Flask API ─▶ enqueue AsyncJob ─▶ Redis (broker) ─▶ Celery worker ─▶ Gemini
   ▲                                          │  (pub/sub)          │
   └──────── SSE relay ◀──────────────────────┴─────────────────────┘
```

## What did NOT change (contracts preserved)

The synchronous routes keep their **exact** responses, so the live frontend is
untouched: `POST /api/automation/collect`, `/execute`, `/approve`,
`/orchestrate/*`. `POST /api/automation/chat/stream` keeps its identical SSE event
contract (`meta`/`chunk`/`done`/`saved`/`error`) — internally it now relays a
worker's pub/sub when the queue is available, and falls back to the original
in-process generator otherwise.

## New surface

| Method / path | Purpose |
|---|---|
| `POST /api/automation/collect/async` | Non-blocking `/collect`: returns `202 {job_id, status}`. |
| `GET /api/jobs/<id>` | Job status/progress/result/error (owner-scoped). |
| `DELETE /api/jobs/<id>` | Request cooperative cancellation. |
| `GET /api/jobs/<id>/stream` | SSE relay of the job's progress events. |

A finished job's `result` is byte-identical to what `/collect` returns.

## Key modules

- `app/models/async_job.py` — `AsyncJob` (DB-persisted state machine:
  `queued→running→completed|failed|cancelled`, `progress`, `result`, `error`,
  `retry_count`, `cancel_requested`, `logs`). Inspectable after a restart.
- `app/tasks/celery_app.py` — the Celery instance + `FlaskTask` (pushes a Flask
  app context per task, like the orchestrator's thread pool). LLM tasks route to
  the `llm` queue; `init_celery(app)` syncs broker/eager settings from config.
- `app/tasks/queue.py` — `enqueue_llm()`: create the job, dispatch to Celery, or
  run inline when `QUEUE_ENABLED=false` or the broker is unreachable.
- `app/tasks/llm_tasks.py` — the work (`run_llm_job` Celery task + `run_job_inline`
  fallback), reusing `collect_service.collect`/`stream_reply` unchanged. Transient
  failures (timeout / conn / 5xx / 429 / open circuit) retry up to `JOB_RETRIES`;
  4xx/validation/auth are terminal.
- `app/tasks/events.py` — Redis pub/sub (`publish`/`subscribe`/`open_subscription`
  /`listen`); best-effort, no-ops when Redis is down.
- `app/automation/llm_extractor.py` — the Gemini HTTP calls are now wrapped in the
  repo's `CircuitBreaker`, so repeated transport failures fail fast instead of each
  burning a 20s timeout (still degrades to rule-based routing).

## Concurrency cap

LLM tasks run only on the `llm` queue, whose worker is started with
`--concurrency=MAX_CONCURRENT_LLM`. Surplus jobs wait in the queue instead of
spawning unbounded parallel Gemini calls. `worker_prefetch_multiplier=1` +
`task_acks_late=True` keep the cap honest and redeliver a killed worker's job.

## Companion hardening (the actual observed-502 fix)

The 502 seen in production was a client flood of `/api/automation/execute`
(a *tool* endpoint — no Gemini) against 2 workers, and the rate limiter never
tripped because `memory://` storage is per-process. Now that Redis exists:

- `RATELIMIT_STORAGE_URI` → Redis in prod, so `AUTOMATION_RATE_LIMIT` is enforced
  **across** workers (a flood becomes `429`s, not a meltdown).
- `PROXY_FIX_HOPS` wires `ProxyFix` so the limiter keys on the real client IP
  behind the edge proxy, not the proxy's single IP.

## Configuration (`backend/.env.example`)

`REDIS_URL`, `QUEUE_ENABLED` (default true), `MAX_CONCURRENT_LLM` (5),
`QUEUE_TIMEOUT` (60), `JOB_RETRIES` (3), `SSE_HEARTBEAT` (15), `WORKER_COUNT`,
`RATELIMIT_STORAGE_URI`, `PROXY_FIX_HOPS`.

## Deploying

`docker-compose.yml` (local) and `docker-compose.prod.yml` add a `redis` service
and a `worker` service (same image; `command: celery -A app.tasks.celery_app.celery
worker -Q llm,default --concurrency=$MAX_CONCURRENT_LLM`). Prod sets
`RATELIMIT_STORAGE_URI=$REDIS_URL` and `PROXY_FIX_HOPS` to the number of proxies in
front of the backend. Scale workers with `--scale worker=N` (workers are
stateless — all state is in Mongo).

```bash
docker compose up -d --build          # local: backend + worker + redis + …
docker compose -f docker-compose.prod.yml up -d --build   # prod
```

## Verification

- **Automated:** `cd backend && ../venv/bin/python -m pytest` → **823 passed**
  (804 prior + 19 new in `tests/test_async_jobs.py`). New tests cover the model,
  inline degradation, the async API + ownership/404, cancellation, retry
  classification, and the Celery (eager) dispatch path — all with **no Redis**.
- **Live cross-process (real Redis + a real worker):** verified 2026-07-16 —
  `/collect/async` runs on a separate worker and completes (`matched=True,
  tool=weather_current`); a chat job streams `meta→done→finished` over pub/sub via
  subscribe-before-dispatch (no lost events); a 6-job batch all completes.

## Deferred (Phase 2)

Metrics/monitoring endpoints (queue depth, Gemini latency, utilization),
correlation-ID structured logging, and migrating the React frontend onto the async
endpoints (it still uses the preserved sync/stream routes). All additive; none
change the contracts landed here.
