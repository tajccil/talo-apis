# 05 · Calendar aggregation & Daily Brief

TALO's core value is one schedule across fragmented calendars. The aggregator
merges Google + Microsoft + iOS-synced events into a single canonical feed that
the Daily Brief and calendar views consume. Code:
`backend/app/calendar/calendar_aggregator.py`, `backend/app/api/calendar.py`,
`backend/app/brief/`.

## Sources → unified events → brief

```mermaid
flowchart TD
    subgraph sources["Per-user connected sources"]
        g["Google Calendar<br/>(OAuth connection)"]
        m["Outlook / Microsoft Graph<br/>(OAuth connection)"]
        i["iOS EventKit<br/>POST /api/calendar/ios-sync (push, full-replace)"]
    end

    g --> agg
    m --> agg
    i --> agg

    agg["calendar_aggregator.get_unified_events(user, start, end)"] --> norm["normalize each to<br/>{id, title, start_time, end_time, location, provider}"]
    norm --> dedupe["dedupe by (start_time, title.lower())<br/>provider precedence Google &gt; Microsoft &gt; iOS"]
    dedupe --> sort["sort by start_time"]
    sort --> feed(["GET /api/calendar/events → merged feed"])

    feed --> brief["brief_service.get_daily_brief(date)<br/>today's events, sorted"]
    brief --> out(["GET /api/brief/daily"])

    subgraph resilience["Resilience"]
        note["each source wrapped in try/except:<br/>one provider failing (e.g. Graph timeout)<br/>never fails the whole feed"]
    end
    agg -.-> note
```

## iOS sync (full-replace) feeding the aggregator

```mermaid
sequenceDiagram
    participant App as iOS app
    participant API as /api/calendar/ios-sync
    participant DB as MongoDB (IosSyncedEvent)
    App->>API: POST { events: [...] } on foreground
    API->>API: validate payload (400 on malformed, no partial write)
    API->>DB: soft-delete prior batch, insert new batch
    Note over API,DB: full replace, not incremental diff
    App->>API: GET /api/calendar/events
    API->>DB: query live iOS events + Google + MS
    API-->>App: unified feed incl. provider="ios"
```

## Notes

- **Single canonical event shape** is reused everywhere (aggregator, brief, week
  view) — no second schema.
- **Provider-failure isolation** mirrors the brief's "API fails → brief still
  loads" rule; the Microsoft connector adds a 10s timeout + circuit breaker.
- **Scope note (E3-01):** the "events-only MVP" brief currently also populates
  weather/travel/greeting (work from later stories E3-02/E3-03) — see
  [`../solutions/`](../solutions/) for the status caveat.
