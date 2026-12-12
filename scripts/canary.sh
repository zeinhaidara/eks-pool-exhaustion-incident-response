#!/usr/bin/env bash
# Pre-release checks, each run against ONE extra replica (ingest-canary) with a cold pool.
#   canary     VERSION [WINDOW]       analyse its per-replica share of traffic under the CURRENT upstream condition
#   fault-test VERSION [MODE RATE]    same, but first inject a fault into the upstream (default: slow 1.0), then restore
#   smoke      VERSION                naive post-deploy smoke test: 20 sequential POSTs against a HEALTHY upstream
# WINDOW is the analysis window in production seconds (default 120).
# Gate: error rate <= 5%, p95 <= half the gateway timeout, pool saturation (active/max) <= 0.8, no waiters.
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=/dev/null
[ -f .run/state.env ] && . .run/state.env
export TIME_SCALE=${TIME_SCALE:-10} ORDERING=${ORDERING:-app-first}
case "$ORDERING" in app-first) export ACQUIRE_TIMEOUT=${ACQUIRE_TIMEOUT:-29.4};; *) export ACQUIRE_TIMEOUT=${ACQUIRE_TIMEOUT:-30.6};; esac
UP=http://127.0.0.1:${UPSTREAM_PORT:-8081}
cmd=${1:?}; export CANARY_VERSION=${2:?}
upstream() { curl -fsS -X POST "$UP/control" -d "{\"mode\":\"$1\",\"rate\":$2}" >/dev/null; }
saved=$(curl -fsS "$UP/control")
restore() { curl -fsS -X POST "$UP/control" -d "$saved" >/dev/null || true; docker compose --profile canary rm -sf ingest-canary >/dev/null 2>&1 || true; }
trap restore EXIT
docker compose --profile canary up -d --no-deps --force-recreate ingest-canary >/dev/null 2>&1
sleep 4
LG="docker compose --profile load run --rm --no-deps -T loadgen python -m sim.loadgen --target ingest-canary:8080"
case "$cmd" in
  smoke)      upstream healthy 0; REPORT=$($LG --smoke 20 | tail -n 1) ;;
  fault-test) upstream "${3:-slow}" "${4:-1.0}"; REPORT=$($LG --once 120 --ingest-share 0.25 | tail -n 1) ;;
  canary)     REPORT=$($LG --once "${3:-120}" --ingest-share 0.25 | tail -n 1) ;;
  *) echo "usage: canary.sh canary|fault-test|smoke VERSION" >&2; exit 2 ;;
esac
echo "REPORT $REPORT"
python3 - "$cmd" "$CANARY_VERSION" "$REPORT" "$TIME_SCALE" <<'PY'
import json, sys
cmd, version, report, ts = sys.argv[1:]
r = json.loads(report); limit_ms = 0.5 * 30 * 1000 / float(ts)
checks = {"error_rate<=0.05": r["error_rate"] <= 0.05,
          f"p95<={limit_ms:.0f}ms": r["p95_ms"] is not None and r["p95_ms"] <= limit_ms}
if cmd != "smoke":
    checks.update({"saturation<=0.8": r["saturation"] <= 0.8, "no waiters": r["max_waiting"] == 0})
ok = all(checks.values())
print(f"{cmd} {version}: {'PASS' if ok else 'FAIL'}  " + " ".join(f"{k}={'ok' if v else 'BAD'}" for k, v in checks.items()))
sys.exit(0 if ok else 1)
PY
