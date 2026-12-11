"""v2.5.1 (fix): retries outside connection scope, retry budget, jittered backoff,
circuit breaker, and an acquire timeout well below the gateway timeout."""
import random
import threading
import time
from collections import deque

MAX_ATTEMPTS = 3
BACKOFF = 1.0          # production seconds, doubled per attempt, full jitter
ACQUIRE_CAP = 2.0      # production seconds; never wait longer than this for a connection


class RetryBudget:
    """Retries may add at most ~10% extra upstream calls."""
    def __init__(self, ratio=0.1, cap=10.0):
        self.ratio, self.cap, self.tokens, self.lock = ratio, cap, 0.0, threading.Lock()   # starts empty: no retry burst

    def deposit(self):
        with self.lock:
            self.tokens = min(self.cap, self.tokens + self.ratio)

    def withdraw(self):
        with self.lock:
            if self.tokens >= 1:
                self.tokens -= 1
                return True
            return False


class CircuitBreaker:
    """Opens when >=50% of the last 20 calls failed; then lets one probe through per cooldown."""
    def __init__(self, cooldown, window=20, min_calls=10, threshold=0.5):
        self.cooldown, self.min_calls, self.threshold = cooldown, min_calls, threshold
        self.results, self.open_until, self.probing = deque(maxlen=window), 0.0, False
        self.lock = threading.Lock()

    def allow(self):
        """Returns 'closed', 'probe', or None (shed)."""
        with self.lock:
            if self.open_until == 0.0:
                return "closed"
            if time.monotonic() < self.open_until or self.probing:
                return None
            self.probing = True
            return "probe"

    def record(self, ok, kind):
        with self.lock:
            if kind == "probe":
                self.probing = False
                self.results.clear()
                self.open_until = 0.0 if ok else time.monotonic() + self.cooldown
            elif self.open_until == 0.0:
                self.results.append(ok)
                failed = self.results.count(False)
                if len(self.results) >= self.min_calls and failed / len(self.results) >= self.threshold:
                    self.open_until = time.monotonic() + self.cooldown


_state = {}


def _policy(ctx):
    if not _state:
        _state["breaker"] = CircuitBreaker(cooldown=ctx.scaled(10))
        _state["budget"] = RetryBudget()
    return _state["breaker"], _state["budget"]


def fetch_with_policy(ctx):
    breaker, budget = _policy(ctx)
    kind = breaker.allow()
    if kind is None:
        return None                                 # breaker open: degrade immediately
    budget.deposit()
    for attempt in range(MAX_ATTEMPTS):
        try:
            result = ctx.fetch_upstream()
            breaker.record(True, kind)
            return result
        except TimeoutError:
            if kind == "probe" or attempt == MAX_ATTEMPTS - 1 or not budget.withdraw():
                break
            time.sleep(random.uniform(0, ctx.scaled(BACKOFF * 2 ** attempt)))
    breaker.record(False, kind)
    return None


def ingest(ctx, item):
    enrichment = fetch_with_policy(ctx)             # no connection held
    with ctx.db(timeout=min(ctx.acquire_timeout, ctx.scaled(ACQUIRE_CAP))) as conn:
        conn.execute(
            "insert into items (key, enrichment, status) values (%s, %s, 'done')",
            (item["key"], ctx.as_json(enrichment)),
        )
    return {"key": item["key"], "enriched": enrichment is not None}
