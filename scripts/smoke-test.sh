#!/usr/bin/env bash
# Smoke test for a Stockradar Docker image: starts it like a fresh install and
# checks that it runs. Used by the GitHub workflow before an image is published.
#
#   scripts/smoke-test.sh <image>
#
# Needs Docker and curl. Makes no requests to Yahoo (the database is empty).
set -euo pipefail

IMAGE="${1:?usage: smoke-test.sh <image>}"
NAME="stockradar-smoke-$$"
PORT="${SMOKE_PORT:-17337}"
URL="http://127.0.0.1:$PORT"
AUTH="broker:smoke-password"

cleanup() {
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    docker volume rm "$NAME-data" >/dev/null 2>&1 || true
}
trap cleanup EXIT

fail() {
    echo "SMOKE TEST FAILED: $*"
    echo "--- container log:"
    docker logs "$NAME" 2>&1 | tail -n 50 || true
    exit 1
}

code() { curl -s -o /dev/null -w '%{http_code}' "$@" || true; }

# A new, empty volume is owned by root, like ./data created by Docker on a fresh install.
echo "Starting $IMAGE"
docker run -d --name "$NAME" -p "$PORT:7337" \
    -e STOCKRADAR_PASSWORD="${AUTH#*:}" \
    -v "$NAME-data:/data" \
    "$IMAGE" >/dev/null

for _ in $(seq 1 40); do
    [ "$(code "$URL/healthz")" = "200" ] && break
    [ "$(docker inspect -f '{{.State.Running}}' "$NAME")" = "true" ] || fail "container stopped"
    sleep 1
done

check() {  # check <expected status> <description> <curl args...>
    local expected="$1" what="$2"; shift 2
    local got
    got="$(code "$@")"
    [ "$got" = "$expected" ] || fail "$what: expected HTTP $expected, got $got"
    echo "ok   $what"
}

check 200 "health check"                    "$URL/healthz"
check 401 "API locked without login"        "$URL/api/status"
check 401 "wrong user name refused"         -u "admin:${AUTH#*:}" "$URL/api/status"
check 200 "login as broker"                 -u "$AUTH" "$URL/api/status"
check 200 "start page"                      -u "$AUTH" "$URL/"
check 200 "web ui script"                   -u "$AUTH" "$URL/static/app.js"
check 200 "stock list"                      -u "$AUTH" "$URL/api/stocks"
check 200 "settings"                        -u "$AUTH" "$URL/api/settings"
check 200 "message preview"                 -u "$AUTH" -X POST -H "Content-Type: application/json" -d "{}" "$URL/api/settings/preview"

docker exec "$NAME" test -f /data/stockradar.db || fail "database was not created in /data"
echo "ok   database created"
[ "$(docker exec "$NAME" sh -c 'stat -c %u /proc/1')" != "0" ] || fail "app runs as root"
echo "ok   app does not run as root"

LOG="$(docker logs "$NAME" 2>&1)"
case "$LOG" in
    *Traceback*) fail "Python error in the log" ;;
esac
echo "ok   no errors in the log"

echo "SMOKE TEST PASSED"
