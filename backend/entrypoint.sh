#!/bin/sh
set -e

# Apply database migrations, then serve.
echo "Running database migrations…"
flask --app wsgi db upgrade || echo "WARN: migrations skipped/failed (is the DB reachable?)"

echo "Starting gunicorn…"
exec gunicorn -b 0.0.0.0:5000 wsgi:app --workers "${WEB_CONCURRENCY:-2}" --timeout 120
