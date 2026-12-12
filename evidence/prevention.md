# Pre-release checks vs the regression

TIME_SCALE=10; seconds below are production seconds (real seconds x 10). Gate: errors<=5%, p95<=15 s equivalent, pool saturation<=0.8, no waiters.

| check | version | window | verdict | errors | p95 ms (real) | max pool active/max | max waiters |
|---|---|---|---|---|---|---|---|
| smoke, healthy upstream | v2.5.0 | - | PASS | 0.0 | 25.0 | 0 | 0 |
| smoke, healthy upstream | v2.4.1 | - | PASS | 0.0 | 24.9 | 0 | 0 |
| smoke, healthy upstream | v2.5.1 | - | PASS | 0.0 | 24.0 | 0 | 0 |
| fault injection, slow upstream | v2.5.0 | 120 | FAIL | 0.483 | 6203.2 | 1.0 | 45 |
| fault injection, slow upstream | v2.4.1 | 120 | PASS | 0.0 | 1006.8 | 0.05 | 0 |
| fault injection, slow upstream | v2.5.1 | 120 | PASS | 0.0 | 1004.6 | 0.05 | 0 |
| canary window 13s (< fill 32.8s) | v2.5.0 | 13 | PASS | 0.0 | 35.1 | 0.55 | 0 |
| canary window 82s (> fill 32.8s) | v2.5.0 | 82 | FAIL | 0.0 | 3314.9 | 1.0 | 4 |
| canary window 82s | v2.4.1 | 82 | PASS | 0.0 | 1004.3 | 0.05 | 0 |
| canary window 82s | v2.5.1 | 82 | PASS | 0.0 | 1005.5 | 0.05 | 0 |

The smoke test passes v2.5.0 because with a healthy upstream no retry ever runs: the connection is held for ~20 ms. Only a fault (slow or flaky upstream) exposes it.
