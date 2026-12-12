# EKS Pool Exhaustion Incident Response

A local incident simulation, built with Docker Compose. A release adds retry logic that calls an external API while holding a database connection. When that API slows down, each service's connection pool fills up. One gateway route then returns 5xx at the gateway timeout, while every other route, the database and the deployment status all look healthy.

## Architecture

```mermaid
flowchart LR
  L[loadgen] --> G[gateway<br/>30 s timeout<br/>JSON access log]
  G -->|POST /api/v1/ingest| I[ingest x4<br/>pool max 20<br/>/metrics]
  G -->|other routes| C[core]
  I --> P[(Postgres<br/>max_connections 200)]
  I -->|enrichment call| U[external API<br/>healthy / slow / flaky]
```

| Version | Behaviour |
|---|---|
| v2.4.1 | Calls the external API once with no connection held; on timeout it degrades and still writes the row. |
| v2.5.0 | The regression. It checks out a connection, opens a transaction, then retries the external call while holding it. |
| v2.5.1 | The fix. Retries happen outside the connection, under a retry budget, with jittered backoff and a circuit breaker; acquire timeout is capped at 2 s. |

`make diff` prints the v2.4.1 → v2.5.0 change, which is where a developer should look.

## Run it

Requirements: Docker with Compose v2, `make`, `python3` and `curl`. Tested on an Apple Silicon Mac and on `ubuntu-latest` in CI.

```
make baseline     # v2.4.1, external API times out on 5% of calls, load running
make deploy-bad   # v2.5.0, external API now times out on 60% of calls
make triage       # diagnostics, saved to evidence/triage/triage.txt
make rollback     # back to v2.4.1 with the fault still active
make verify       # exits non-zero unless ingest has recovered
make down
```

Other targets:

- `make test` runs everything unattended (about 8 minutes).
- `make fault-test`, `make canary` and `make smoke` are the pre-release checks.
- `make evidence` regenerates `evidence/`.

## Expected output

After `make deploy-bad`, `make triage` shows the following (from `evidence/triage/triage.txt`):

```
route                  n   5xx   5xx%  status counts              p50ms   p95ms  avg upstream ms by status
/api/v1/ingest      1107   327  29.5%  {200: 780, 500: 1, 504: 326}    1905    3004  {200: 1250.9, 500: 2941.8, 504: 3003.4}
/api/v1/items        303     0   0.0%  {200: 303}                    22      23  {200: 21.8}
/api/v1/status       303     0   0.0%  {200: 303}                    22      23  {200: 21.7}

{"version": "v2.5.0", "pool": {"max": 20, "active": 20, "idle": 0, "waiting": 33}}
{"version": "v2.5.0", "pool": {"max": 20, "active": 16, "idle": 4, "waiting": 0}}
{"version": "v2.5.0", "pool": {"max": 20, "active": 20, "idle": 0, "waiting": 40}}
{"version": "v2.5.0", "pool": {"max": 20, "active": 16, "idle": 4, "waiting": 0}}

        state        | count 
---------------------+-------
                     |     5
 active              |     1
 idle in transaction |    70
 idle                |    10

postgres cpu=2.95%
```

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `TIME_SCALE` | 10 | Production seconds per real second. At 10, the 30 s timeouts run as 3 s; `TIME_SCALE=1` is real time. |
| `ORDERING` | app-first | `app-first`: the pool gives up just before the gateway, and the app returns 500. `gateway-first`: it gives up just after, and the gateway returns 504. |
| `GATEWAY_TIMEOUT`, `ACQUIRE_TIMEOUT` | 30, 29.4 | In production seconds; the two are independent. |
| `INGEST_RPS` | 6 | Production requests per second on the ingest route. |

## Evidence

- `evidence/triage/`: triage output during the incident.
- `evidence/orderings.md`: what changes when the pool or the gateway times out first.
- `evidence/prevention.md`: which pre-release checks catch v2.5.0, and which do not.
- `evidence/pool-fill.md`: measured pool-fill time, which sets the minimum canary window.

The incident runbook is in [docs/runbook.md](docs/runbook.md).

## Limits

This is a simulation, not EKS.

- Docker Compose stands in for Kubernetes and ArgoCD. A deploy is a container recreate, and a rollback is the same step with the old version.
- The services are Python, not a JVM. The pool is a small custom one, and the thread dump comes from Python's `faulthandler`.
- The 5xx rate is load-sensitive near pool capacity: about 23% / 46% / 62% at 5.5 / 6 / 6.5 production req/s.
- In the app-first ordering, 504s still outnumber 500s. Requests that win a connection late cannot finish before the gateway deadline.
- Timings are compressed by `TIME_SCALE`. The tests assert bands, never exact timings.
