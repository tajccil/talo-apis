"""Async job layer: a Celery worker pool that runs blocking Gemini/LLM work off
the HTTP request path, so a slow call can never exhaust Gunicorn threads.

Public surface:
- ``celery`` / ``init_celery`` (``celery_app``) — the Celery instance + Flask wiring.
- ``enqueue_llm`` (``queue``) — create an ``AsyncJob`` and dispatch it (or run it
  inline when the queue is disabled / Redis is unreachable).
- ``publish`` / ``subscribe`` (``events``) — Redis pub/sub for streaming progress.
"""
