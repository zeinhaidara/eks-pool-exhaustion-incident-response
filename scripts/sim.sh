#!/usr/bin/env bash
# Scenario operations. State (version, ordering, time scale) lives in .run/state.env.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p .run
STATE=.run/state.env
ENV_ORDERING=${ORDERING:-}; ENV_TS=${TIME_SCALE:-}
# shellcheck source=/dev/null
[ -f "$STATE" ] && . "$STATE"
ORDERING=${ENV_ORDERING:-${ORDERING:-}}; TIME_SCALE=${ENV_TS:-${TIME_SCALE:-}}
APP_VERSION=${APP_VERSION:-v2.4.1}; ORDERING=${ORDERING:-app-first}; TIME_SCALE=${TIME_SCALE:-10}
case "$ORDERING" in
  app-first)     : "${ACQUIRE_TIMEOUT:=29.4}" ;;   # pool gives up just BEFORE the gateway (30 s)
  gateway-first) : "${ACQUIRE_TIMEOUT:=30.6}" ;;   # pool gives up just AFTER the gateway
  *) echo "ORDERING must be app-first or gateway-first" >&2; exit 2 ;;
esac
export APP_VERSION ORDERING TIME_SCALE ACQUIRE_TIMEOUT GATEWAY_TIMEOUT=${GATEWAY_TIMEOUT:-30}
GW=http://127.0.0.1:${GATEWAY_PORT:-8080}
UP=http://127.0.0.1:${UPSTREAM_PORT:-8081}
dc() { docker compose "$@"; }
save() { printf 'APP_VERSION=%s\nORDERING=%s\nTIME_SCALE=%s\n' "$APP_VERSION" "$ORDERING" "$TIME_SCALE" > "$STATE"; }
fault() { curl -fsS -X POST "$UP/control" -d "{\"mode\":\"$1\",\"rate\":$2}" >/dev/null; echo "upstream: mode=$1 rate=$2"; }
wait_ready() {
  for _ in $(seq 1 60); do
    if curl -fsS "$GW/api/v1/status" >/dev/null 2>&1 &&
       [ "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$GW/api/v1/ingest" -d '{}')" != "502" ]; then return 0; fi
    sleep 1
  done
  echo "stack not ready" >&2; exit 1
}
case "${1:-}" in
  up)       save; dc up -d --build --wait postgres upstream core ingest gateway; wait_ready
            dc --profile load up -d loadgen ;;
  deploy)   APP_VERSION=$2; save; echo "deploying ingest $2 (ordering=$ORDERING)"
            dc up -d --no-deps --force-recreate --wait ingest gateway; wait_ready
            dc --profile load up -d --no-deps loadgen ;;
  reorder)  ORDERING=$2; save; unset ACQUIRE_TIMEOUT; exec "$0" deploy "$APP_VERSION" ;;
  fault)    fault "$2" "$3" ;;
  down)     dc --profile load --profile canary down -v --remove-orphans; rm -f "$STATE" ;;
  *) echo "usage: sim.sh up|deploy VERSION|reorder ORDERING|fault MODE RATE|down" >&2; exit 2 ;;
esac
