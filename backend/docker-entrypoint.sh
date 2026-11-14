#!/bin/sh
# Apply migrations before serving; DATABASE_URL is read by migrations/env.py and never printed.
set -eu

cd /app
alembic -c /app/alembic.ini upgrade head
exec uvicorn app:app --host 0.0.0.0 --port 8000 --no-server-header
