#!/usr/bin/env bash
# Local test runner: the same suites and commands as .github/workflows, run on this machine.
# GitHub Actions only runs on manual dispatch (docs/CI.ko.md); a PR records this script's summary.
#
#   scripts/test-local.sh                      # all suites
#   scripts/test-local.sh agent backend        # selected suites
#
# Suites: agent contract backend recommendation web integration
# Needs: Python 3.13 (or PYTHON=...), Node.js 22 + npm (web), Docker (backend, integration).
# Per-worktree venvs live in .venv-test/ (rebuilt when their dependency files change);
# logs go to test-results/local/<suite>.log. Exit status is non-zero if any suite failed.
# Written for the bash 3.2 that ships with macOS.
set -uo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$ROOT" || exit 2
PY=${PYTHON:-python3.13}
command -v "$PY" >/dev/null 2>&1 || PY=python3
ALL="agent contract backend recommendation web integration"
SUITES=${*:-$ALL}
VENVS="$ROOT/.venv-test"
LOGS="$ROOT/test-results/local"
mkdir -p "$VENVS" "$LOGS"
# Values a developer shell may export would change the backend and compose behaviour.
unset LOCAL_OWNER_TOKEN CATALOG_DATA_KEY DB_PASSWORD WEB_PORT COMPOSE_PROJECT_NAME DATABASE_URL

CLEANUP=":"
cleanup() { eval "$CLEANUP"; }
trap cleanup EXIT

for suite in $SUITES; do
    case " $ALL " in *" $suite "*) ;; *) echo "unknown suite: $suite (one of: $ALL)" >&2; exit 2 ;; esac
done

digest() { "$PY" -c 'import hashlib, sys; h = hashlib.sha256()
for a in sys.argv[1:]:
    h.update(a.encode())
    try: h.update(open(a, "rb").read())
    except OSError: pass
print(h.hexdigest())' "$@"; }

# ensure_venv NAME "DEPENDENCY FILES" PIP-ARGS... -> prints the venv python
ensure_venv() {
    local name=$1 files=$2 dir="$VENVS/$1" stamp
    shift 2
    # shellcheck disable=SC2086
    stamp=$(digest "$PY" $files "$@")
    if [ ! -x "$dir/bin/python" ] || [ "$(cat "$dir/.stamp" 2>/dev/null)" != "$stamp" ]; then
        rm -rf "$dir"
        "$PY" -m venv "$dir" >&2 && "$dir/bin/python" -m pip install -q --upgrade pip >&2 \
            && "$dir/bin/python" -m pip install -q "$@" >&2 || return 1
        echo "$stamp" > "$dir/.stamp"
    fi
    echo "$dir/bin/python"
}

free_port() { "$PY" -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])'; }

run_agent() {
    local py
    py=$(ensure_venv agent "agent/pyproject.toml agent/requirements-test.txt" \
        -r agent/requirements-test.txt -e "./agent[test]") || return 1
    (cd agent && "$py" -m pytest tests ../tests/test_hardware_contract.py -q && "$py" -m ruff check src tests)
}

run_contract() {
    local py
    py=$(ensure_venv backend backend/pyproject.toml -e "./backend[test]") || return 1
    # Ops/release tooling (scripts/*.py) is stdlib-only; its unit tests need no Docker. They run
    # first so the summary line stays the backend contract count; both always run.
    local status=0
    "$py" -m pytest tests/ops -q || status=1
    (cd backend && "$py" -m pytest tests -m 'not database' -q) || status=1
    return $status
}

run_backend() {
    local py container port password
    py=$(ensure_venv backend backend/pyproject.toml -e "./backend[test]") || return 1
    password=$("$PY" -c 'import secrets; print(secrets.token_hex(12))')
    container=$(docker run --rm -d -e POSTGRES_DB=local_llm_compass_test -e POSTGRES_USER=test_user \
        -e POSTGRES_PASSWORD="$password" -p 127.0.0.1::5432 postgres:17) || return 1
    CLEANUP="$CLEANUP; docker stop $container >/dev/null 2>&1"
    port=$(docker port "$container" 5432 | head -n 1 | sed 's/.*://')
    for _ in $(seq 60); do docker exec "$container" pg_isready -U test_user -q && break; sleep 1; done
    sleep 1
    (
        cd backend || exit 1
        export DATABASE_URL="postgresql+psycopg://test_user:$password@127.0.0.1:$port/local_llm_compass_test"
        if [ -d migrations/versions ]; then
            "$py" -m alembic upgrade head && "$py" -m alembic downgrade base && "$py" -m alembic upgrade head || exit 1
        fi
        "$py" -m pytest tests -q
    )
    local status=$?
    docker stop "$container" >/dev/null 2>&1
    return $status
}

run_recommendation() {
    local py
    py=$(ensure_venv recommendation recommendation/pyproject.toml -e "./recommendation[test]") || return 1
    (cd recommendation && "$py" -m pytest tests -q)
}

run_web() {
    (cd web && npm ci --no-audit --no-fund && npm run lint && npm test && npm run build)
}

run_integration() {
    local py project
    py=$(ensure_venv integration tests/integration/requirements.txt -r tests/integration/requirements.txt) || return 1
    project="llmc-local-$$"
    (
        export COMPOSE_PROJECT_NAME="$project" WEB_PORT COMPASS_BASE_URL
        WEB_PORT=$(free_port)
        COMPASS_BASE_URL="http://127.0.0.1:$WEB_PORT"
        export DB_PASSWORD LOCAL_OWNER_TOKEN CATALOG_DATA_KEY
        DB_PASSWORD=$("$PY" -c 'import secrets; print(secrets.token_urlsafe(24))')
        LOCAL_OWNER_TOKEN=$("$PY" -c 'import secrets; print(secrets.token_urlsafe(32))')
        CATALOG_DATA_KEY=$("$PY" -c 'import base64, secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())')
        trap 'docker compose down --volumes --remove-orphans --rmi local >/dev/null 2>&1' EXIT
        docker compose config --quiet \
            && docker compose up --build --wait --wait-timeout 180 \
            && "$py" -m pytest tests/integration -q \
            && PATH="$(dirname "$py"):$PATH" bash tests/integration/check_persistence.sh \
            && "$py" -m pytest tests/integration -q
    )
}

# The release gate (scripts/release.py) reads test-results/local/summary.md: the commit and
# whether tracked files were modified are taken before any suite runs.
source_commit=$(git rev-parse HEAD)
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then worktree=dirty; else worktree=clean; fi
summary=""
failed=0
for suite in $SUITES; do
    printf '== %s ... ' "$suite"
    start=$(date +%s)
    "run_$suite" > "$LOGS/$suite.log" 2>&1
    status=$?
    took=$(( $(date +%s) - start ))
    last=$(grep -E '[0-9]+ (passed|failed)' "$LOGS/$suite.log" | tail -n 1 | sed 's/^ *//')
    if [ $status -eq 0 ]; then result=PASS; else result=FAIL; failed=1; fi
    echo "$result (${took}s) $last"
    summary="$summary
| $suite | $result | ${last:-see test-results/local/$suite.log} |"
done

report="| suite | result | last summary line |
| --- | --- | --- |
${summary#?}"
echo
echo "$report"
echo
echo "commit $(git rev-parse --short HEAD) on $(uname -sm), $(date -u +%Y-%m-%dT%H:%M:%SZ)"
printf '%s\n\nsource_commit %s worktree %s on %s, %s\n' "$report" "$source_commit" "$worktree" \
    "$(uname -sm)" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$LOGS/summary.md"
exit $failed
