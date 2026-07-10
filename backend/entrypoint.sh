#!/bin/sh
set -e

# MongoDB (MongoEngine) needs no schema migrations — collections and indexes
# are created lazily on first use. Just serve.
echo "Starting gunicorn…"
# --access-logfile - sends the access log to stdout, so `docker compose logs
# backend` shows every request. Without it OAuth callbacks are invisible and
# there is no way to tell "the provider never redirected back" from "it did and
# we 500'd".
exec gunicorn -b 0.0.0.0:5000 wsgi:app \
  --workers "${WEB_CONCURRENCY:-2}" \
  --timeout 120 \
  --access-logfile - \
  --error-logfile -
