#!/usr/bin/env bash
# Narrated walkthrough: healthy -> bad release -> triage -> rollback -> verify, with the upstream fault left on.
# DEMO_PAUSE=1 waits for Enter between steps (default: short sleeps). Output of triage goes to .run/, not evidence/.
set -euo pipefail
cd "$(dirname "$0")/.."
step() { echo; echo "## $*"; }
say() { echo "   > $*"; }
pause() { if [ "${DEMO_PAUSE:-0}" = 1 ]; then read -r -p "   [Enter] "; else sleep "${DEMO_SLEEP:-3}"; fi; }
fault_state() { echo "   upstream control: $(./scripts/upstream-ctl.sh)"; }

step "1. Baseline: v2.4.1, upstream mostly healthy"
make -s baseline >/dev/null
make -s live
pause

step "2. Bad release: v2.5.0 retries while holding a database connection"
make -s deploy-bad >/dev/null 2>&1
say "the external API now times out on 60% of calls, and v2.5.0 holds a connection for every retry."
sleep 25
EVIDENCE_DIR=.run/demo-triage ./scripts/triage.sh 2>&1 | sed -n '/=== 1\./,/=== 2\./p;/=== 4\./,/=== 6\./p' | grep -v '^=== 2'
say "pools are full with waiters, and the database shows idle-in-transaction sessions: connections held, not doing work."
pause

step "3. Rollback to v2.4.1, with the fault still on"
fault_state
say "the external API is still failing 60% of the time; v2.4.1 does not hold connections while waiting on it, so it holds."
make -s rollback >/dev/null 2>&1
say "the brief 5xx spike during the pod replacement is old and new pods swapping at once; a RollingUpdate with maxUnavailable: 0 and maxSurge: 1 keeps capacity up and avoids it."
pause

step "4. Verify: same fault, healthy service"
sleep 15
make -s verify
fault_state
say "still the same 60% fault; ingest is healthy because the pools no longer fill."
