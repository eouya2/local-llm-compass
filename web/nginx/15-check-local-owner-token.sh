#!/bin/sh
# Refuse to start unless LOCAL_OWNER_TOKEN is a plain URL-safe token, so it cannot
# break out of the quoted nginx value it is substituted into. Never prints the token.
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
