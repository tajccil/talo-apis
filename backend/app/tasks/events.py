"""Redis pub/sub for streaming a job's progress to any subscribed client.

The worker ``publish()``es lifecycle events on a per-job channel; the SSE relay
endpoints ``subscribe()`` and forward them. Everything here is BEST-EFFORT and
never raises: if Redis is unreachable, ``publish`` is a no-op and ``subscribe``
yields nothing, so callers fall back to reading the job's terminal state from the
database (mirrors the Qdrant "degrade to no-op when the backend is down" pattern).

Pub/sub is fire-and-forget, so a client that subscribes *after* the worker
finishes will miss the live events — the relay endpoints handle that by reading
the authoritative status/result from the ``AsyncJob`` document first, then
tailing the channel only for the still-live portion.
"""
from __future__ import annotations

import json
import logging

from flask import current_app

log = logging.getLogger(__name__)

# Lifecycle event names published on a job channel. "finished" is the sentinel
# that ends a stream (always published last, after "done" or "error").
EVENT_STARTED = "job_started"
EVENT_THINKING = "thinking"
EVENT_PROGRESS = "progress"
EVENT_CHUNK = "chunk"
EVENT_DONE = "done"
EVENT_ERROR = "error"
EVENT_CANCELLED = "cancelled"
EVENT_FINISHED = "finished"

_TERMINAL_EVENTS = frozenset({EVENT_FINISHED})

# Process-local Redis handle + a "known down" flag so we don't reconnect on every
# call once we've seen it's unavailable.
_redis = None
_redis_unavailable = False


def _client():
    """A shared Redis client, or None if Redis isn't configured/reachable.

    Never raises — a connection problem just disables streaming (the caller uses
    the DB-persisted job state instead)."""
    global _redis, _redis_unavailable
    if _redis is not None:
        return _redis
    if _redis_unavailable:
        return None
    url = current_app.config.get("REDIS_URL")
    if not url:
        _redis_unavailable = True
        return None
    try:
        import redis  # local import so the dependency is optional at import time

        client = redis.Redis.from_url(url, socket_connect_timeout=2, socket_timeout=5)
        client.ping()
        _redis = client
        return _redis
    except Exception as exc:  # noqa: BLE001 - any failure => streaming disabled
        log.warning("Redis unavailable, job streaming disabled: %s", exc)
        _redis_unavailable = True
        return None


def reset_client_cache() -> None:
    """Drop the cached client + down-flag (tests toggle Redis availability)."""
    global _redis, _redis_unavailable
    _redis = None
    _redis_unavailable = False


def available() -> bool:
    """True if Redis is reachable (so streaming/pub-sub can be used)."""
    return _client() is not None


def channel(job_id: str) -> str:
    return f"talo:job:{job_id}"


def publish(job_id: str, event: str, data: dict | None = None) -> None:
    """Publish one event on the job's channel. Best-effort; never raises."""
    client = _client()
    if client is None:
        return
    try:
        client.publish(channel(job_id), json.dumps({"event": event, "data": data or {}}))
    except Exception as exc:  # noqa: BLE001
        log.warning("job %s publish(%s) failed: %s", job_id, event, exc)


def finish(job_id: str, status: str) -> None:
    """Publish the end-of-stream sentinel so subscribers stop cleanly."""
    publish(job_id, EVENT_FINISHED, {"status": status})


def open_subscription(job_id: str):
    """Open and register a pub/sub subscription for a job's channel, returning the
    pubsub handle (or None if Redis is unavailable).

    Callers that must not miss early events (the streaming-chat relay) subscribe
    with this BEFORE dispatching the job, so the worker cannot publish before the
    subscription is active (pub/sub is fire-and-forget with no replay). Pair with
    ``listen()`` and always ``pubsub.close()`` when done."""
    client = _client()
    if client is None:
        return None
    try:
        pubsub = client.pubsub(ignore_subscribe_messages=True)
        pubsub.subscribe(channel(job_id))
        return pubsub
    except Exception as exc:  # noqa: BLE001
        log.warning("job %s open_subscription failed: %s", job_id, exc)
        return None


def listen(pubsub, heartbeat_seconds: int = 15):
    """Yield ``(event, data)`` from an already-open ``pubsub`` until the
    ``finished`` sentinel. Emits ``("heartbeat", None)`` on idle so the relay can
    send an SSE keep-alive and notice a disconnected client. Does NOT close the
    pubsub — the caller owns its lifetime."""
    while True:
        try:
            msg = pubsub.get_message(timeout=heartbeat_seconds)
        except Exception as exc:  # noqa: BLE001 - connection dropped mid-stream
            log.warning("job stream listen failed: %s", exc)
            return
        if msg is None:
            yield ("heartbeat", None)
            continue
        try:
            payload = json.loads(msg["data"])
        except (ValueError, TypeError, KeyError):
            continue
        event = payload.get("event", "")
        yield (event, payload.get("data") or {})
        if event in _TERMINAL_EVENTS:
            return


def subscribe(job_id: str, heartbeat_seconds: int = 15):
    """Convenience: open a subscription and ``listen()`` on it, closing when done.
    Yields nothing if Redis is unavailable. Used by the generic job-stream
    endpoint (which reads the DB first, so a small subscribe-after race is fine)."""
    pubsub = open_subscription(job_id)
    if pubsub is None:
        return
    try:
        yield from listen(pubsub, heartbeat_seconds)
    finally:
        try:
            pubsub.close()
        except Exception:  # noqa: BLE001
            pass
