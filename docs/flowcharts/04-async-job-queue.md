# 04 · Async job queue

Blocking Gemini/LLM work runs on a **Celery worker pool** (Redis broker), never on
the Gunicorn request threads — so a slow call can't exhaust the pool and cause a
502. Progress streams back over Redis pub/sub. Code: `backend/app/tasks/` +
`backend/app/api/jobs.py`. Full write-up: [`../ASYNC_JOB_QUEUE.md`](../ASYNC_JOB_QUEUE.md).

## Enqueue → worker → result (with degradation)

```mermaid
flowchart TD
    req(["POST /api/automation/collect/async"]) --> mk["enqueue_llm: create AsyncJob (queued)<br/>app/tasks/queue.py"]
    mk --> gate{"QUEUE_ENABLED<br/>and Redis reachable?"}

    gate -->|"no (disabled / Redis down)"| inline["run_job_inline (this process)<br/>retries transient errors"]
    gate -->|"yes"| dispatch["run_llm_job.delay() → 'llm' queue"]

    dispatch --> broker[("Redis broker")]
    broker --> worker["Celery worker picks up<br/>--concurrency = MAX_CONCURRENT_LLM (cap)"]
    worker --> core["_run_core: mark running →<br/>collect_service.collect(...)"]
    core --> gem["Gemini via llm_extractor<br/>(CircuitBreaker-wrapped)"]
    gem --> store["store result on AsyncJob<br/>status = completed"]
    inline --> store

    store --> pub["publish done + finished (pub/sub)"]
    mk -->|"202 {job_id, status}"| client(["Client"])
    client -->|"GET /api/jobs/&lt;id&gt;"| poll["poll status/result"]
    client -->|"GET /api/jobs/&lt;id&gt;/stream"| relay["SSE relay of pub/sub"]
    pub --> relay
    store --> poll

    core -.->|"transient (timeout/5xx/429/open circuit)"| retry["retry ≤ JOB_RETRIES (backoff)"]
    core -.->|"terminal (4xx/validation)"| failed["status = failed"]
    retry -.-> core
```

## Streaming chat via the worker (contract preserved)

`POST /api/automation/chat/stream` keeps its exact SSE contract
(`meta`/`chunk`/`done`/`saved`/`error`). When the queue is available it runs the
turn on the worker and relays pub/sub; **subscribe-before-dispatch** guarantees no
early event is lost. Otherwise it falls back to the in-process generator.

```mermaid
sequenceDiagram
    participant FE as Frontend (fetch+ReadableStream)
    participant API as /chat/stream
    participant R as Redis pub/sub
    participant W as Celery worker
    FE->>API: POST message
    alt QUEUE_ENABLED and Redis up
        API->>API: create AsyncJob(kind=chat)
        API->>R: open_subscription(job)  %% before dispatch
        API->>W: run_llm_job.delay(job)
        W->>W: stream_reply(): collect() with on_chunk
        W-->>R: meta · chunk* · done · saved
        R-->>API: relay events
        API-->>FE: SSE meta/chunk/done/saved
        W-->>R: finished (sentinel)
    else Redis down / queue off
        API->>API: in-process stream_reply()
        API-->>FE: SSE meta/chunk/done/saved
    end
```

## Cancellation

```mermaid
flowchart LR
    d(["DELETE /api/jobs/&lt;id&gt;"]) --> flag["set cancel_requested = true"]
    flag --> chk["worker checks between steps"]
    chk -->|"before running / after collect"| canc["status = cancelled<br/>publish cancelled + finished"]
```

## Notes

- **Concurrency cap** is structural: LLM tasks route to the `llm` queue, whose
  worker sets `--concurrency=MAX_CONCURRENT_LLM`; `prefetch_multiplier=1` +
  `acks_late` keep it honest and redeliver a killed worker's job.
- **AsyncJob** (`app/models/async_job.py`) persists every job, so status survives
  a worker restart and the workers stay stateless.
- **Config:** `REDIS_URL`, `QUEUE_ENABLED`, `MAX_CONCURRENT_LLM`, `JOB_RETRIES`,
  `QUEUE_TIMEOUT`, `SSE_HEARTBEAT` (`backend/.env.example`).
