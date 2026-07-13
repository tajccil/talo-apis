# TALO APIs — Delivery Documentation

Developer-facing documentation for the TALO backend, written **one file per ticket, after each ticket is completed**.

Unlike the internal notes in [`../docs/`](../docs/) (epic specs + short solution logs), this folder is the **integration guide**: for every finished ticket it explains, in order,

1. **What we built** — the feature and the endpoints it added/changed.
2. **How to pass the parameters** — every field, its type, and whether it's required.
3. **How to send requests** — copy-paste `curl` / JavaScript examples.
4. **How to see the response** — the exact JSON you get back, success and error.
5. **How to connect this API** — auth, base URL, and end-to-end wiring.

## Layout

```
documentation/
└── epic/
    ├── epic-0/                                   ← Epic E0 — Chat Assistant Core  ✅
    │   ├── README.md                             ← epic overview + shared "how to connect"
    │   ├── E0-01-extend-automation-routing.md    ← ticket US-E0-API-1
    │   └── E0-02-chat-attachments-endpoint.md    ← ticket US-E0-API-2
    └── epic-1/                                    ← Epic E1 — Auth & Calendar Foundation  ✅
        ├── README.md                             ← epic overview + status + credential blockers
        ├── E1-01-email-password-auth.md
        ├── E1-02-harden-google-oauth.md
        ├── E1-03-microsoft-oauth-graph-calendar.md
        ├── E1-04-apple-signin.md
        ├── E1-05-calendar-aggregator.md
        └── E1-06-ios-eventkit-sync.md
```

One folder per epic (`epic-0`, `epic-1`, …), one Markdown file per ticket inside it. When a ticket's tests are green, its file is written/finalised here.

## Epics

| Epic | Title | Status | Docs |
|------|-------|--------|------|
| **E0** | Chat Assistant Core | ✅ Done | [epic/epic-0/](epic/epic-0/README.md) |
| **E1** | Auth & Calendar Foundation | ✅ Done | [epic/epic-1/](epic/epic-1/README.md) |

> Full backlog, priorities and milestones: [`../docs/tickets.md`](../docs/tickets.md).

## Conventions used in every ticket doc

- **Base URL (local/Docker dev):** `http://localhost:5000`
- **Auth:** every endpoint requires a signed-in session — see [epic-0/README.md → How to connect](epic/epic-0/README.md#how-to-connect-this-api-shared-by-all-tickets).
- **Content type:** JSON (`application/json`) unless a ticket says `multipart/form-data`.
- **Error shape:** `{"error": "<slug>", "message": "<human text>"}` with an HTTP status code.
