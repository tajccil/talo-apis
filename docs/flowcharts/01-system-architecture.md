# 01 · System architecture

Containers and how they connect. The repo ships a same-origin stack
(`docker-compose.yml` local, `docker-compose.prod.yml` prod); current production
fronts it with Apache (see [`../EDGE_PROXY.md`](../EDGE_PROXY.md)).

```mermaid
flowchart TB
    browser["Browser / mobile app"]

    subgraph host["Deployment host (docker compose)"]
        edge["Edge proxy<br/>Caddy (TLS) → nginx SPA<br/>prod today: Apache<br/>serves built SPA + proxies /api/*"]

        subgraph be["backend (gunicorn, gthread)"]
            flask["Flask app factory<br/>app/__init__.py<br/>ProxyFix · CORS · rate limit"]
        end

        subgraph wk["worker (celery)"]
            celery["celery -A app.tasks.celery_app.celery<br/>-Q llm,default<br/>--concurrency=MAX_CONCURRENT_LLM"]
        end

        mongo[("MongoDB<br/>mongoengine models")]
        qdrant[("Qdrant<br/>vector memory")]
        redis[("Redis<br/>broker + result backend<br/>pub/sub + rate-limit store")]
        uploads[["uploads volume<br/>chat attachments"]]
    end

    subgraph cloud["External services"]
        gemini["Gemini API"]
        google["Google APIs"]
        ms["Microsoft Graph"]
    end

    browser -->|HTTPS| edge
    edge -->|"/api/*"| flask
    edge -->|"static SPA"| browser

    flask --> mongo
    flask --> qdrant
    flask --> redis
    flask --> uploads
    flask -.->|"sync tool calls"| google
    flask -.->|"sync tool calls"| ms
    flask -.->|"LLM (sync/degrade path)"| gemini

    redis <-->|"tasks + pub/sub"| celery
    celery --> mongo
    celery --> qdrant
    celery --> gemini
    celery --> google
    celery --> ms
```

## Notes

- **`backend` and `worker` share one image** (`backend/Dockerfile`); the worker
  just overrides the command to run Celery. Both read the same `backend/.env`.
- **Degradation:** if `redis` is unavailable, `app/tasks/queue.py` runs jobs
  inline and `events.py` no-ops pub/sub — the app keeps serving (mirrors the
  Qdrant "no-op when down" pattern in `app/integrations/qdrant_client.py`).
- **Scale:** workers are stateless (all state in Mongo), so `--scale worker=N`
  adds capacity horizontally.
- **Edge correctness:** `PROXY_FIX_HOPS` must equal the number of proxies in
  front of gunicorn, or the rate limiter keys on the proxy IP (one global bucket).
