#!/bin/sh
set -e

# MongoDB (MongoEngine) needs no schema migrations — collections and indexes
# are created lazily on first use. Just serve.
echo "Starting gunicorn…"
# --access-logfile - sends the access log to stdout, so `docker compose logs
# backend` shows every request. Without it OAuth callbacks are invisible and
# there is no way to tell "the provider never redirected back" from "it did and
# we 500'd".
# --worker-class gthread + --threads: the new streaming chat endpoint
# (POST /api/automation/chat/stream) holds its worker for the full duration of
# an SSE response. With the default sync worker class, WEB_CONCURRENCY workers
# would cap concurrent streaming chats at that same number, starving every
# other request behind them. gthread lets each worker serve multiple
# connections concurrently via a thread pool instead.
exec gunicorn -b 0.0.0.0:5000 wsgi:app \
  --workers "${WEB_CONCURRENCY:-2}" \
  --worker-class gthread \
  --threads "${WEB_THREADS:-4}" \
  --timeout 120 \
  --access-logfile - \
  --error-logfile -
