# Measured pool-fill time (v2.5.0, one replica, cold pool, upstream flaky 60%)

- Pool reached active=max after **32.8 production s** (3.3 real s at TIME_SCALE=10).
- First client-visible error: none inside the window.
- A canary window of 13.0 s saw saturation 0.55 and passed; a window of 82.0 s saw saturation 1.0, 4 waiters, p95 3314.9 ms and failed.
- Numbers vary run to run; tests assert bands only. The fill time depends on load per replica relative to pool capacity.
