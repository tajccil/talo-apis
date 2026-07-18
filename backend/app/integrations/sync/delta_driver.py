"""The one generic Microsoft Graph ``/delta`` driver.

Given a ``(user, service_key, resource)``, it advances that resource's
incremental sync by one tick: fetch the changed items since the persisted
cursor, normalize each via the connector's declared normalizer, hand them to
:mod:`app.services.knowledge_ingest_service` (Phase 1 persist), follow paging up
to a per-tick cap, and persist the ``@odata.deltaLink`` for next time.

Cursor lifecycle per :class:`SyncState`:
- No cursor → ``initial_path`` (with ``$select``); first full traversal =
  backfill, page-capped, storing ``@odata.nextLink`` between ticks.
- ``@odata.deltaLink`` reached → store it, ``phase=delta``; subsequent ticks
  follow the deltaLink and see only changes (incl. ``@removed`` deletions).
- ``410 Gone`` (expired deltaLink) → clear cursor, full resync.
- ``429`` → honor ``Retry-After``, mark ``throttled`` + ``next_run_at``.

Irregular sources (Microsoft To Do's two-level lists→tasks, OneNote's no-delta
timestamp watermark) declare ``cursor_type="custom"`` and implement
``sync_fetch_page(client, cursor)`` on the connector; the driver delegates the
fetch to them but keeps all the SyncState/ingest bookkeeping here.
"""
from __future__ import annotations

import logging
from datetime import timedelta

import requests

from app.integrations.core import permission_policy as pp
from app.integrations.core import token_manager
from app.integrations.core.registry import get_connector
from app.integrations.microsoft.graph_client import GraphClient
from app.models.sync_state import (
    CURSOR_DELTA,
    CURSOR_NEXT,
    PHASE_BACKFILL,
    PHASE_DELTA,
    STATUS_BACKFILLING,
    STATUS_ERROR,
    STATUS_IDLE,
    STATUS_SYNCING,
    STATUS_THROTTLED,
    SyncState,
)
from app.models.types import utcnow
from app.services import knowledge_ingest_service as ingest

log = logging.getLogger(__name__)

_DEFAULT_PAGE_CAP = 5
_PREFER = 'IdType="ImmutableId", outlook.timezone="UTC"'


def source_config(connector, resource: str) -> dict | None:
    for src in getattr(connector, "SYNC_SOURCES", []) or []:
        if src.get("resource") == resource:
            return src
    return None


def get_or_create_state(user_id: str, service_key: str, resource: str) -> SyncState:
    state = SyncState.objects(user_id=user_id, service_key=service_key, resource=resource).first()
    if state is None:
        state = SyncState(user_id=user_id, service_key=service_key, resource=resource)
        state.save()
    return state


def run_source(user, service_key: str, resource: str, *, config,
               client: GraphClient | None = None, page_cap: int | None = None) -> dict:
    """Advance one resource's sync by one tick. Returns a result summary and
    never raises — transport/HTTP errors are recorded on the SyncState."""
    user_id = str(user.id)
    state = get_or_create_state(user_id, service_key, resource)
    result = {"seen": 0, "upserted": 0, "removed": 0, "status": state.status}

    connector = get_connector(service_key, user)
    if connector is None:
        return _fail(state, result, "connector not found")
    cfg = source_config(connector, resource)
    if cfg is None:
        return _fail(state, result, f"no SYNC_SOURCES entry for resource '{resource}'")

    is_custom = cfg.get("cursor_type") == "custom"
    account = None
    if client is None:
        try:
            account = pp.require_connected_service(user, service_key)
        except pp.IntegrationError as exc:
            # Not connected / missing scope / revoked — record and skip; never
            # crash the sync batch (run_source must never raise).
            return _fail(state, result, str(getattr(exc, "message", exc)))
        # Custom sources (Microsoft To Do/OneNote, Gmail, Google Calendar) fetch
        # via the connector's own client (Graph or googleapiclient) inside
        # sync_fetch_page — only the Graph /delta path needs a GraphClient here.
        if not is_custom:
            client = GraphClient(account, service_key)

    page_cap = page_cap or config.get("KNOWLEDGE_SYNC_PAGE_CAP", _DEFAULT_PAGE_CAP)
    state.status = STATUS_BACKFILLING if state.phase == PHASE_BACKFILL else STATUS_SYNCING
    state.save()

    # A 401/auth error usually means the cached access token was stale; invalidate
    # it and retry once with a fresh token (mirrors base_connector's live-tool
    # 401-retry). Works for both providers: Graph raises requests.HTTPError, the
    # Google client raises googleapiclient HttpError (caught generically below).
    for attempt in (1, 2):
        try:
            if is_custom:
                _run_custom(connector, cfg, user_id, service_key, resource, state, result, page_cap)
            else:
                _run_delta(client, connector, cfg, user_id, service_key, resource, state, result, page_cap, config)
            break
        except requests.HTTPError as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status == 401 and attempt == 1 and account is not None:
                log.info("delta_driver: %s/%s got 401 — refreshing token and retrying", service_key, resource)
                token_manager.invalidate_access_token(account)
                client = GraphClient(account, service_key)  # next call mints a fresh token
                continue
            return _handle_http_error(exc, state, result)
        except Exception as exc:  # noqa: BLE001 — a sync must never crash the worker
            # Custom-source failure (e.g. Google HttpError): refresh the token and
            # retry once, then give up gracefully.
            if attempt == 1 and account is not None:
                log.info("delta_driver: %s/%s failed (%s) — refreshing token and retrying",
                         service_key, resource, type(exc).__name__)
                token_manager.invalidate_access_token(account)
                continue
            return _fail(state, result, str(exc))

    state.last_synced_at = utcnow()
    state.last_error = None
    state.error_count = 0
    if state.phase == PHASE_DELTA:
        state.status = STATUS_IDLE
    state.save()
    result["status"] = state.status
    return result


def _run_delta(client, connector, cfg, user_id, service_key, resource, state, result, page_cap, config):
    normalize = getattr(connector, cfg["normalize"])
    url, params = _start_request(cfg, state, config)
    headers = {"Prefer": _PREFER}
    pages = 0
    while pages < page_cap:
        data = client.get(url, params=params, headers=headers)
        params = None  # $select only rides the first request; next/deltaLink encode it
        _consume_page(data.get("value", []), normalize, user_id, service_key, state, result)

        delta_link = data.get("@odata.deltaLink")
        next_link = data.get("@odata.nextLink")
        if delta_link:
            state.cursor = delta_link
            state.cursor_kind = CURSOR_DELTA
            state.phase = PHASE_DELTA
            return
        if next_link:
            state.cursor = next_link
            state.cursor_kind = CURSOR_NEXT
            state.phase = PHASE_BACKFILL
            url = next_link
            pages += 1
            continue
        return  # no continuation token — done for now
    # Hit the page cap mid-backfill: cursor already points at the next page.
    state.save()


def _run_custom(connector, cfg, user_id, service_key, resource, state, result, page_cap):
    """Delegate fetching to the connector's ``sync_fetch_page`` for irregular
    resources, keeping all SyncState/ingest bookkeeping here."""
    fetch = getattr(connector, "sync_fetch_page")
    normalize = getattr(connector, cfg["normalize"])
    cursor = state.cursor
    pages = 0
    while pages < page_cap:
        items, next_cursor, cursor_kind, done = fetch(cfg, cursor)
        _consume_page(items, normalize, user_id, service_key, state, result)
        cursor = next_cursor
        state.cursor = next_cursor
        if cursor_kind:
            state.cursor_kind = cursor_kind
        pages += 1
        if done:
            state.phase = PHASE_DELTA
            return


def _consume_page(items, normalize, user_id, service_key, state, result):
    for raw in items or []:
        result["seen"] += 1
        state.items_seen = (state.items_seen or 0) + 1
        if isinstance(raw, dict) and raw.get("@removed"):
            if ingest.remove_item(user_id, service_key, raw.get("id")):
                result["removed"] += 1
                state.items_removed = (state.items_removed or 0) + 1
            continue
        normalized = normalize(raw)
        if not normalized:
            continue
        item, changed = ingest.persist_item(user_id, service_key, _item_type(state, normalized), normalized)
        if item is not None and changed:
            result["upserted"] += 1
            state.items_upserted = (state.items_upserted or 0) + 1


def _item_type(state, normalized) -> str:
    return normalized.get("item_type") or "note"


def _start_request(cfg, state, config):
    """Return ``(url, params)`` for this tick's first request — the stored
    cursor if resuming, else the initial delta path with ``$select`` (+ any
    initial params, e.g. the calendar window)."""
    if state.cursor and state.cursor_kind in (CURSOR_DELTA, CURSOR_NEXT):
        return state.cursor, None
    params = {}
    if cfg.get("select"):
        params["$select"] = ",".join(cfg["select"])
    params.update(_initial_params(cfg, config))
    return cfg["initial_path"], (params or None)


def _initial_params(cfg, config) -> dict:
    """Per-source initial query params. Calendar's calendarView/delta needs a
    start/end window; everything else needs none."""
    builder = cfg.get("initial_params")
    if callable(builder):
        return builder(config) or {}
    if isinstance(builder, dict):
        return dict(builder)
    return {}


def _handle_http_error(exc: requests.HTTPError, state: SyncState, result: dict) -> dict:
    resp = getattr(exc, "response", None)
    status = getattr(resp, "status_code", None)
    if status == 410:  # deltaLink expired — full resync next tick
        state.cursor = None
        state.cursor_kind = CURSOR_DELTA
        state.phase = PHASE_BACKFILL
        state.status = STATUS_IDLE
        state.last_error = "deltaLink expired (410) — will full-resync"
        state.save()
        result["status"] = state.status
        return result
    if status == 429:  # throttled — honor Retry-After (the shared breaker does not)
        retry_after = 60
        try:
            retry_after = int((resp.headers or {}).get("Retry-After", "60"))
        except (TypeError, ValueError):
            retry_after = 60
        state.status = STATUS_THROTTLED
        state.next_run_at = utcnow() + timedelta(seconds=retry_after)
        state.last_error = f"throttled (429), retry after {retry_after}s"
        state.save()
        result["status"] = state.status
        return result
    return _fail(state, result, f"HTTP {status}")


def _fail(state: SyncState, result: dict, message: str) -> dict:
    state.status = STATUS_ERROR
    state.last_error = message[:500]
    state.error_count = (state.error_count or 0) + 1
    state.save()
    result["status"] = STATUS_ERROR
    result["error"] = message
    log.warning("delta_driver: %s/%s failed: %s", state.service_key, state.resource, message)
    return result
