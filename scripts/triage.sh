#!/usr/bin/env bash
# Local equivalents of the production triage commands. Output is saved under $EVIDENCE_DIR.
#   kubectl logs -l app=ingest ... | grep   ->  docker compose logs ingest | grep
#   CloudWatch Logs Insights                ->  tools/logstats.py over the gateway/ingest JSON logs
#   psql ... pg_stat_activity               ->  the same SQL via docker compose exec postgres
#   jcmd 1 Thread.print                     ->  SIGUSR1 -> faulthandler thread dump
#   git log/grep v2.4.1..v2.5.0             ->  diff of sim/versions/
#   argocd app history / kubectl rollout    ->  n/a locally (the Makefile deploy/rollback targets stand in)
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
OUT=${EVIDENCE_DIR:-evidence/triage}
SINCE=${TRIAGE_SINCE:-60s}
mkdir -p "$OUT"
sec() { echo; echo "=== $* ==="; }
{
  # shellcheck source=/dev/null
  . .run/state.env 2>/dev/null
  echo "triage at $(date -u +%FT%TZ)  version=${APP_VERSION:-?} ordering=${ORDERING:-?} time_scale=${TIME_SCALE:-?} (1 real s = ${TIME_SCALE:-?} production s)"

  [ "$(docker compose logs --no-log-prefix --since 10s gateway 2>/dev/null | wc -l)" -gt 0 ] ||
    echo "WARNING: no request reached the gateway in the last 10 s, so pools and sessions below are idle; start load with: docker compose --profile load up -d loadgen"

  sec "1. gateway: per-route status counts, request time, upstream time (Insights: stats count(*) by route, status)"
  docker compose logs --no-log-prefix --since "$SINCE" gateway | python3 tools/logstats.py gateway

  sec "2. ingest: docker compose logs ingest | grep -i 'pool exhausted' | head  (kubectl logs -l app=ingest ... equivalent)"
  docker compose logs --since "$SINCE" ingest | grep -i "pool exhausted" | head -n 5

  sec "3. ingest: pool-exhausted errors per bin (Insights: filter like /pool exhausted/ | stats count(*) by bin)"
  docker compose logs --no-log-prefix --since "$SINCE" ingest | python3 tools/logstats.py pool 5

  sec "4. pool state per replica (/metrics)"
  PY="import urllib.request;print(urllib.request.urlopen('http://localhost:8080/metrics').read().decode())"
  for i in 1 2 3 4; do docker compose exec -T --index $i ingest python -c "$PY"; done

  sec "5. database: connection states (psql)"
  docker compose exec -T postgres psql -U sim -d sim -c "select state, count(*) from pg_stat_activity group by state"

  sec "6. database CPU (docker stats, 100% = one core)"
  docker stats --no-stream --format 'postgres cpu={{.CPUPerc}}' "$(docker compose ps -q postgres)"

  sec "7. thread dump of ingest replica 1: where are request threads? (jcmd Thread.print equivalent)"
  docker compose exec -T --index 1 ingest python -c "import os,signal;os.kill(1,signal.SIGUSR1)"
  sleep 1
  docker compose logs --no-log-prefix --since 5s ingest | grep -o 'File "/app/sim/[^"]*", line [0-9]*' | sort | uniq -c | sort -rn | head -n 8

  sec "8. what changed: diff v2.4.1 -> v2.5.0 (git log/grep equivalent)"
  diff -u sim/versions/v2_4_1.py sim/versions/v2_5_0.py || true
} 2>&1 | tee "$OUT/triage.txt"
