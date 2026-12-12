# Acquire timeout vs gateway timeout (v2.5.0 under the fault)

Gateway timeout = 3000 ms real (30 s at TIME_SCALE).

| ordering | acquire timeout | gateway status counts | pool errors in ingest logs | median ingest error request_ms |
|---|---|---|---|---|
| app-first | just below gateway | {200: 968, 500: 1, 502: 1, 504: 389} | see triage | < gateway timeout (answers first) |
| gateway-first | just above gateway | {200: 713, 504: 301} | 4 | 3060.2 (after the gateway gave up) |

Only app-first produces the backend's own 500 at ~30 s, but even there 504s dominate: requests that win a connection late cannot finish before the gateway deadline. gateway-first yields only 504s, and the app's pool errors arrive after the gateway has given up.
