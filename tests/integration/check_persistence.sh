#!/usr/bin/env bash
# PostgreSQL data must survive recreating every container (`down` without `--volumes`).
# Run from the repository root against a stack started with `docker compose up --wait`.
set -euo pipefail

psql() {
    docker compose exec -T db psql -v ON_ERROR_STOP=1 -U compass -d compass -tA "$@"
}

marker="persist-$(date +%s)-$RANDOM"
psql -c "CREATE TABLE IF NOT EXISTS ci_persistence_probe (marker text PRIMARY KEY)" >/dev/null
psql -c "INSERT INTO ci_persistence_probe VALUES ('$marker')" >/dev/null
before=$(docker compose ps -q db)

docker compose down --remove-orphans
docker compose up --wait --wait-timeout 180

after=$(docker compose ps -q db)
if [[ "$before" == "$after" ]]; then
    echo "db container was not recreated; persistence was not exercised" >&2
    exit 1
fi
if [[ "$(psql -c "SELECT count(*) FROM ci_persistence_probe WHERE marker = '$marker'")" != "1" ]]; then
    echo "marker row lost after recreating the containers" >&2
    exit 1
fi
# Migrations must be idempotent on a kept database: the api comes back ready.
curl -fsS -H "Host: 127.0.0.1:${WEB_PORT:-8080}" "http://127.0.0.1:${WEB_PORT:-8080}/health/ready" >/dev/null
psql -c "DROP TABLE ci_persistence_probe" >/dev/null
echo "persistence: marker kept across container recreation; api ready after restart"
