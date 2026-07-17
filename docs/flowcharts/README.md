# TALO — end-to-end flow charts

Visual map of the whole system: how a request travels from a browser/mobile app
through the edge, the Flask API, the async job workers, the external providers,
and back. Diagrams are [Mermaid](https://mermaid.js.org/) and render inline on
GitLab/GitHub.

| # | Diagram | What it shows |
|---|---------|---------------|
| — | [End-to-end overview](#end-to-end-overview) | The one-page picture of the whole stack (below). |
| 01 | [System architecture](01-system-architecture.md) | Containers, edge proxy, data stores, worker pool. |
| 02 | [Auth & session](02-auth-flow.md) | Email/password + Google/Microsoft/Apple sign-in → session. |
| 03 | [Chat / automation pipeline](03-chat-automation-pipeline.md) | Message → interpret/collect → execute/approve; orchestrate. |
| 04 | [Async job queue](04-async-job-queue.md) | LLM work off the HTTP workers (Celery + Redis + pub/sub). |
| 05 | [Calendar & Daily Brief](05-calendar-and-brief.md) | Multi-provider events → unified feed → brief. |

TALO is a chat-first household assistant: one chat surface over calendars,
weather, maps, email/tasks, and proactive suggestions, across Google + Microsoft
+ Apple/iOS. Backend = Flask (`backend/app`); frontend = React/Vite
(`frontend/src`).

## End-to-end overview

```mermaid
flowchart TB
    subgraph clients["Clients"]
        web["Web SPA (React/Vite)<br/>/, /dashboard, /automation, /explorer"]
        mobile["Mobile app (talo-native)"]
    end

    subgraph edge["Edge (same-origin)"]
        proxy["Reverse proxy<br/>Apache prod / Caddy+nginx repo<br/>serves SPA + proxies /api/*"]
    end

    subgraph api["Flask API (gunicorn)"]
        auth["auth: register/login + OAuth<br/>Google · Microsoft · Apple"]
        autom["automation: interpret · collect · execute · approve · orchestrate"]
        jobs["jobs: async collect + job status/stream"]
        cal["calendar: unified events + iOS sync"]
        brief["brief: daily feed"]
        chat["chat: conversations · messages · attachments"]
        connx["connections · location · maps · memory · audit"]
    end

    subgraph workers["Celery worker pool"]
        wjob["run_llm_job<br/>(llm queue, concurrency-capped)"]
    end

    subgraph data["Data stores"]
        mongo[("MongoDB<br/>users, conversations, jobs, events")]
        qdrant[("Qdrant<br/>long-term memory vectors")]
        redis[("Redis<br/>broker · pub/sub · rate-limit")]
        disk[["Local disk<br/>chat uploads"]]
    end

    subgraph ext["External providers"]
        gemini["Google Gemini (LLM)"]
        gapis["Google APIs<br/>Gmail·Calendar·Tasks·Contacts·Maps·Weather"]
        msapis["Microsoft Graph<br/>Outlook·To Do·OneNote·Teams"]
    end

    web & mobile --> proxy --> auth & autom & jobs & cal & brief & chat & connx

    autom -- "enqueue (async / chat)" --> redis
    jobs -- "enqueue" --> redis
    redis --> wjob
    wjob -- "chunks / done (pub/sub)" --> redis
    jobs -- "SSE relay" --> redis

    autom -. "sync tools (no LLM)" .-> gapis & msapis
    wjob --> gemini
    autom --> gemini
    connx --> gapis & msapis
    cal --> gapis & msapis

    api --> mongo
    wjob --> mongo
    api --> qdrant
    wjob --> qdrant
    api --> redis
    chat --> disk
```

**The key idea (see [04](04-async-job-queue.md)):** blocking Gemini work is
pushed off the HTTP request threads onto the Celery worker pool, so a slow LLM
call can never exhaust Gunicorn and cause a 502. If Redis is down, the queue
degrades to inline execution and everything still works.
