#!/usr/bin/env bash
# Scenario operations. State (version, ordering, time scale) lives in .run/state.env.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p .run
STATE=.run/state.env
ENV_ORDERING=${ORDERING:-}; ENV_TS=${TIME_SCALE:-}; ENV_GP=${GATEWAY_PORT:-}
# shellcheck source=/dev/null
[ -f "$STATE" ] && . "$STATE"
ORDERING=${ENV_ORDERING:-${ORDERING:-}}; TIME_SCALE=${ENV_TS:-${TIME_SCALE:-}}; GATEWAY_PORT=${ENV_GP:-${GATEWAY_PORT:-8080}}
APP_VERSION=${APP_VERSION:-v2.4.1}; ORDERING=${ORDERING:-app-first}; TIME_SCALE=${TIME_SCALE:-10}
case "$ORDERING" in
  app-first)     : "${ACQUIRE_TIMEOUT:=29.4}" ;;   # pool gives up just BEFORE the gateway (30 s)
  gateway-first) : "${ACQUIRE_TIMEOUT:=30.6}" ;;   # pool gives up just AFTER the gateway
  *) echo "ORDERING must be app-first or gateway-first" >&2; exit 2 ;;
esac
export GATEWAY_PORT APP_VERSION ORDERING TIME_SCALE ACQUIRE_TIMEOUT GATEWAY_TIMEOUT=${GATEWAY_TIMEOUT:-30}
GW=http://127.0.0.1:$GATEWAY_PORT
dc() { docker compose "$@"; }
save() { printf 'APP_VERSION=%s\nORDERING=%s\nTIME_SCALE=%s\nGATEWAY_PORT=%s\n' "$APP_VERSION" "$ORDERING" "$TIME_SCALE" "$GATEWAY_PORT" > "$STATE"; }
fault() { ./scripts/upstream-ctl.sh "{\"mode\":\"$1\",\"rate\":$2}" >/dev/null; echo "upstream: mode=$1 rate=$2"; }
# One command at a time: overlapping compose calls remove each other's containers.
mkdir .run/lock 2>/dev/null || { echo "another sim.sh command is running (remove .run/lock if it crashed)" >&2; exit 1; }
trap 'rmdir .run/lock 2>/dev/null' EXIT
clean() { dc --profile load --profile canary down --remove-orphans >/dev/null 2>&1; }
# After clean(): whatever still holds the port is not this stack. Fail early, naming it.
check_port() {
  python3 -c "import socket,sys;sys.exit(socket.create_connection(('127.0.0.1',int(sys.argv[1])),1) and 0)" "$GATEWAY_PORT" 2>/dev/null || return 0
  other=$(docker ps --filter "publish=$GATEWAY_PORT" --format '{{.Label "com.docker.compose.project.working_dir"}}' | head -n 1)
  if [ -n "$other" ]; then echo "port $GATEWAY_PORT is in use by another stack: stop it with 'make down' in $other (or set GATEWAY_PORT=<free port>)" >&2
  else echo "port $GATEWAY_PORT is in use by another process: stop it or set GATEWAY_PORT=<free port>" >&2; fi
  exit 1
}
wait_ready() {
  for _ in $(seq 1 60); do
    if curl -fsS "$GW/api/v1/status" >/dev/null 2>&1 &&
       [ "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$GW/api/v1/ingest" -d '{}')" != "502" ]; then return 0; fi
    sleep 1
  done
  echo "stack not ready" >&2; exit 1
}
case "${1:-}" in
  up)       clean; check_port; save; dc up -d --build --wait postgres upstream core ingest gateway; wait_ready
            dc --profile load up -d loadgen ;;
  deploy)   APP_VERSION=$2; save; echo "deploying ingest $2 (ordering=$ORDERING)"
            dc up -d --wait postgres upstream core   # no-op when running; brings the base back from any dirty state
            dc up -d --no-deps --force-recreate --wait ingest gateway; wait_ready
            dc --profile load up -d --no-deps loadgen ;;
  reorder)  ORDERING=$2; save; unset ACQUIRE_TIMEOUT; rmdir .run/lock; exec "$0" deploy "$APP_VERSION" ;;
  fault)    fault "$2" "$3" ;;
  down)     dc --profile load --profile canary down -v --remove-orphans; rm -f "$STATE" ;;
  *) echo "usage: sim.sh up|deploy VERSION|reorder ORDERING|fault MODE RATE|down" >&2; exit 2 ;;
esac
