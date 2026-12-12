# Runbook: one route returns 5xx near the gateway timeout after a release

Each step lists the command run in this simulation and its production counterpart.

- **Simulation** commands were run against the Docker Compose stack, and the scenario test exercises them.
- **Production** commands were checked for syntax only (`--help`, or a scratch git repo). They were never run against a real cluster.

Assumed production names: namespace `prod`, deployment and Argo app `ingest`, label `app=ingest`.

## 1. Gateway or backend?

One route failing while the others are healthy points at that route's backend, not the gateway.

| | Command |
|---|---|
| Simulation | `docker compose logs --no-log-prefix --since 60s gateway \| python3 tools/logstats.py gateway` |
| Production | CloudWatch Logs Insights on the gateway log group: `filter route = "/api/v1/ingest" \| stats count(*) by bin(1m), status` |

Look for: 5xx on `/api/v1/ingest` only, failed requests close to the gateway timeout, and other routes at 0%.

## 2. What changed?

Argo's two states mean different things:

- **Synced:** the live manifests match git.
- **Healthy:** Argo's resource checks pass (the Deployment is rolled out and its pods are Ready).

Neither state sends a request, so both can be green while users get errors.

| | Command |
|---|---|
| Simulation | `cat .run/state.env` (current version and ordering) |
| Production | `argocd app history ingest` |

## 3. Backend logs

| | Command |
|---|---|
| Simulation | `docker compose logs --since 60s ingest \| grep -i "pool exhausted" \| head -n 5` |
| Production | `kubectl logs -n prod -l app=ingest --since=10m --tail=-1 --prefix \| grep -i "pool exhausted" \| head` |

With a selector, `kubectl logs` keeps only the last 10 lines per pod unless you pass `--tail=-1`.

## 4. Where is the time going?

| Check | Simulation | Production |
|---|---|---|
| Pool state | `docker compose exec -T --index 1 ingest python -c "import urllib.request;print(urllib.request.urlopen('http://localhost:8080/metrics').read().decode())"` | the service's pool metrics |
| DB sessions | `docker compose exec -T postgres psql -U sim -d sim -c "select state, count(*) from pg_stat_activity group by state"` | `psql -h "$RDS_HOST" -U "$DB_USER" -d "$DB_NAME" -c "select state, count(*) from pg_stat_activity group by state"` |
| DB CPU | `docker stats --no-stream "$(docker compose ps -q postgres)"` | RDS CPU metric |
| Thread dump | `docker compose exec -T --index 1 ingest python -c "import os,signal;os.kill(1,signal.SIGUSR1)"`, then read the logs | `kubectl exec -n prod <pod> -- jcmd 1 Thread.print` (needs a JDK in the image) |

Look for:

- pool `active == max` with waiters above zero;
- about `replicas × pool size` sessions in `idle in transaction`;
- low DB CPU;
- request threads parked inside the retry loop.

## 5. Where in the code

| | Command |
|---|---|
| Simulation | `diff -u sim/versions/v2_4_1.py sim/versions/v2_5_0.py` |
| Production | `git log --oneline v2.4.1..v2.5.0` and `git grep -n -i retry v2.5.0 -- src` |

Look for an external call made inside a connection or transaction scope.

## 6. Capture what will be lost, then roll back

Logs persist. Pool and session state do not, so capture the DB sessions and the thread dump from step 4 first (about two minutes).

| | Command |
|---|---|
| Simulation | `make rollback` |
| Production | `git revert --no-edit <image-bump-sha> && git push` in the manifests repo, then `argocd app wait ingest --health --timeout 300` |

If auto-sync is on, Argo undoes a `kubectl rollout undo`. Roll back in git instead.

## 7. Verify

| | Command |
|---|---|
| Simulation | `make verify` (exits non-zero unless ingest 5xx < 2%, other routes < 1% and no pool waiters) |
| Production | `kubectl get deploy ingest -n prod -o jsonpath='{.spec.template.spec.containers[0].image}'`, then the step 1 query until ingest 5xx is zero |

## 8. Before the next release

| | Command |
|---|---|
| Fault injection (slow external API) | `CANARY_VERSION=v2.5.0 make fault-test` (fails) |
| Canary with pool saturation in the gate | `CANARY_VERSION=v2.5.0 CANARY_WINDOW=120 make canary` (fails) |
| What a happy-path smoke test sees | `CANARY_VERSION=v2.5.0 make smoke` (passes, which is the problem) |

Keep the canary window longer than the measured pool-fill time; see `evidence/pool-fill.md`.
