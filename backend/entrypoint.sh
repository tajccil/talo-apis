#!/bin/sh
set -e

# MongoDB (MongoEngine) needs no schema migrations — collections and indexes
# are created lazily on first use. Just serve.
echo "Starting gunicorn…"
exec gunicorn -b 0.0.0.0:5000 wsgi:app --workers "${WEB_CONCURRENCY:-2}" --timeout 120
