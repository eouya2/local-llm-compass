#!/bin/sh
# Apply migrations before serving; DATABASE_URL is read by migrations/env.py and never printed.
set -eu

cd /app
alembic -c /app/alembic.ini upgrade head
if [ "${SEED_DEMO_MODELS:-0}" = "1" ]; then
    # Registration is idempotent for identical metadata; output is the public model records.
    python -m catalog_seed --demo-models > /dev/null
fi
python -m datasets > /dev/null
# app.py writes the access log (request ID, masked path, no query string) instead of uvicorn.
exec uvicorn app:app --host 0.0.0.0 --port 8000 --no-server-header --no-access-log
