# EKS Pool Exhaustion Incident Response

A local incident simulation, built with Docker Compose. A release adds retries that call an external API while holding a database connection. When that API slows down, each service's connection pool fills. One gateway route then returns 5xx near the gateway timeout, while other routes, the database and the deployment status all look healthy.

```mermaid
flowchart LR
  L[loadgen] --> G[gateway<br/>30 s timeout]
  G -->|ingest route| I[ingest x4<br/>pool max 20]
  G -->|other routes| C[core]
  I --> P[(Postgres)]
  I -->|enrichment| U[external API<br/>healthy / slow / flaky]
```

| Version | Behaviour |
|---|---|
| v2.4.1 | One external call, no connection held; on timeout it degrades and still writes. |
| v2.5.0 | The regression: opens a transaction, then retries the external call while holding the connection. |
| v2.5.1 | The fix: retries outside the connection, with a budget, jitter, a circuit breaker and a short acquire timeout. |

`make diff` prints the v2.4.1 to v2.5.0 change, which is where a developer should look.

## Run it
Needs Docker with Compose v2, `make`, `python3` and `curl`.

```
make baseline     # v2.4.1, external API times out on 5% of calls
make deploy-bad   # v2.5.0, external API now times out on 60% of calls
make triage       # diagnostics, saved to evidence/triage/triage.txt
make rollback     # back to v2.4.1, fault still active
make verify       # exits non-zero unless ingest has recovered
make down
```
`make live` prints the URL of an optional live view (pool use per replica, 5xx rate, deploy and rollback markers). Open it before `make deploy-bad`.
`make demo` is a narrated walkthrough of the steps above (about 2 minutes; `DEMO_PAUSE=1` waits for Enter, `DEMO_FAST=1` shortens the waits).
`make test` runs the whole scenario unattended (about 8 minutes). `make smoke`, `make fault-test` and `make canary` are the pre-release checks. `make evidence` regenerates `evidence/`.

## What you see
After `make deploy-bad`, `make triage` shows (excerpt):

```
route                  n   5xx   5xx%  status counts              p50ms   p95ms
/api/v1/ingest      1107   327  29.5%  {200: 780, 500: 1, 504: 326}    1905    3004
/api/v1/items        303     0   0.0%  {200: 303}                        22      23

{"version": "v2.5.0", "pool": {"max": 20, "active": 20, "idle": 0, "waiting": 33}}

 idle in transaction |    70
postgres cpu=2.95%
```

Only the ingest route fails, requests fail near the 3 s gateway timeout, pools are full with waiters, about 70 sessions sit `idle in transaction`, and the database CPU stays low.

## Configuration
- `TIME_SCALE` (default 10): at 10, the 30 s timeouts run as 3 s. `TIME_SCALE=1` is real time.
- `ORDERING`: `app-first` (default) makes the pool give up just before the gateway; `gateway-first` just after. The two timeouts are independent settings.
- `INGEST_RPS` (default 6): production requests per second on the ingest route.

Evidence from one `make evidence` run: [triage](evidence/triage/triage.txt), [orderings](evidence/orderings.md), [pre-release checks](evidence/prevention.md) and [pool-fill time](evidence/pool-fill.md). A healthy-upstream smoke test passes v2.5.0. Fault injection fails it, and so does a canary window longer than the pool-fill time.

## Limits
This is a simulation, not EKS.
- Compose stands in for Kubernetes and ArgoCD; a deploy is a container recreate.
- The services are Python, not a JVM, with a small custom pool.
- The 5xx rate is load-sensitive near pool capacity. In `app-first`, 504s still outnumber 500s. At 3 req/s, 35–41% of ingest requests still fail, all as 504s with no pool saturation (three retries exceed the gateway timeout on their own); at 12 req/s the pools are full with about 95 waiters per replica and 80% fail, mostly as the app's own 500s.
- Status mix: the simulation produces mostly gateway 504s with a minority of pool-exhausted 500s, while the scenario reports 500s at about 30 s; cause and fix are the same either way (see [orderings](evidence/orderings.md)).
- Timings are compressed by `TIME_SCALE`. Tests assert bands, not exact timings.
