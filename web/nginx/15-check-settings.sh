#!/bin/sh
# Refuse to start unless LOCAL_OWNER_TOKEN is a plain URL-safe token and WEB_PORT a
# canonical port number, so neither can break out of the nginx values they are
# substituted into. Never prints the token.
set -eu

token="${LOCAL_OWNER_TOKEN:-}"
case "$token" in
    *[!A-Za-z0-9_-]*) valid=no ;;
    *) valid=yes ;;
esac
if [ "$valid" != yes ] || [ "${#token}" -lt 32 ] || [ "${#token}" -gt 256 ]; then
    echo "$0: LOCAL_OWNER_TOKEN must be 32-256 URL-safe characters ([A-Za-z0-9_-])" >&2
    exit 1
fi

port="${WEB_PORT:-}"
case "$port" in
    ''|0*|*[!0-9]*) valid=no ;;
    *) valid=yes ;;
esac
if [ "$valid" != yes ] || [ "${#port}" -gt 5 ] || [ "$port" -gt 65535 ]; then
    echo "$0: WEB_PORT must be a port number 1-65535 without leading zeros" >&2
    exit 1
fi
