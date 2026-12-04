#!/bin/sh
set -eu
cd "$(dirname "$0")"

fail() { printf '%s\n' "$1" >&2; exit 1; }

command -v docker >/dev/null && docker compose version >/dev/null 2>&1 \
    || fail 'Docker Desktop 또는 Docker와 Compose 플러그인을 설치하세요.'
command -v curl >/dev/null || fail '로컬 앱 설치에 curl이 필요합니다.'

if ! docker info >/dev/null 2>&1; then
    [ "$(uname -s)" = Darwin ] || fail 'Docker를 시작한 뒤 다시 실행하세요.'
    printf '%s\n' 'Docker Desktop을 시작합니다.'
    open -a Docker || fail 'Docker Desktop을 열 수 없습니다.'
    remaining=60
    until docker info >/dev/null 2>&1; do
        [ "$remaining" -gt 0 ] || fail 'Docker가 준비되지 않았습니다. Docker Desktop 상태를 확인하세요.'
        sleep 2
        remaining=$((remaining - 2))
    done
fi

if [ ! -e .env ]; then
    command -v openssl >/dev/null || fail '첫 실행의 .env 생성에 OpenSSL이 필요합니다.'
    db_password=$(openssl rand -hex 32)
    owner_token=$(openssl rand -hex 32)
    catalog_key=$(openssl rand -base64 32)
    catalog_key=$(printf '%s' "$catalog_key" | tr '+/' '-_')
    (umask 077; set -C; printf 'DB_PASSWORD=%s\nLOCAL_OWNER_TOKEN=%s\nCATALOG_DATA_KEY=%s\n' \
        "$db_password" "$owner_token" "$catalog_key" > .env)
fi

ready() {
    case "$1" in
        127.0.0.1:*) curl -qfsS --noproxy 127.0.0.1 --max-time 3 "http://$1/health/ready" >/dev/null 2>&1 ;;
        *) return 1 ;;
    esac
}

address=$(docker compose port web 80 2>/dev/null || :)
if ! ready "$address"; then
    printf '%s\n' 'Local LLM Compass 서버를 시작합니다.'
    docker compose up --build --wait
    address=$(docker compose port web 80)
fi
case "$address" in
    127.0.0.1:*) ;;
    *) fail '로컬 web 서비스의 127.0.0.1 포트를 찾을 수 없습니다.' ;;
esac

installer=$(mktemp "${TMPDIR:-/tmp}/llm-compass-start.XXXXXXXX")
trap 'rm -f "$installer"' EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
curl -qfsS --noproxy 127.0.0.1 --connect-timeout 5 --max-time 30 \
    "http://$address/agent/app.sh" -o "$installer"
sh "$installer" "$@"
