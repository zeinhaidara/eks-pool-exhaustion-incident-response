#!/usr/bin/env python3
"""Local stand-ins for the log queries used in production triage.

  gateway : per route and status -> count, avg upstream response time   (stats count(*) by status, route)
  pool    : pool-exhausted errors per time bin, plus the first few lines (filter @message like /pool exhausted/)
Reads JSON lines on stdin."""
import json
import sys
from collections import Counter, defaultdict


def events(lines):
    for line in lines:
        line = line.strip()
        if line.startswith("{"):
            try:
                yield json.loads(line)
            except ValueError:
                pass


def pct(values, p):
    values = sorted(values)
    return values[int(p * (len(values) - 1))] if values else 0.0


def gateway_summary(evs):
    """-> {route: {n, five_xx, rate, status{code:n}, p50_ms, p95_ms, failed_median_ms, avg_upstream_ms{code:ms}}}"""
    by_route = defaultdict(list)
    for e in evs:
        if e.get("svc") == "gateway" and e.get("msg") == "access":
            by_route[e["route"]].append(e)
    out = {}
    for route, rows in by_route.items():
        status = Counter(r["status"] for r in rows)
        failed = [r for r in rows if r["status"] >= 500]
        up = defaultdict(list)
        for r in rows:
            up[r["status"]].append(r["upstream_response_time_ms"])
        out[route] = {
            "n": len(rows), "five_xx": len(failed), "rate": len(failed) / len(rows),
            "status": dict(sorted(status.items())),
            "p50_ms": pct([r["request_time_ms"] for r in rows], 0.5),
            "p95_ms": pct([r["request_time_ms"] for r in rows], 0.95),
            "failed_median_ms": pct([r["request_time_ms"] for r in failed], 0.5),
            "avg_upstream_ms": {c: round(sum(v) / len(v), 1) for c, v in sorted(up.items())},
        }
    return out


def pool_errors(evs):
    return [e for e in evs if e.get("level") == "ERROR" and "pool exhausted" in e.get("msg", "")]


def print_gateway(summary):
    print(f"{'route':<18}{'n':>6}{'5xx':>6}{'5xx%':>7}  {'status counts':<24}{'p50ms':>8}{'p95ms':>8}  avg upstream ms by status")
    for route, s in sorted(summary.items()):
        print(f"{route:<18}{s['n']:>6}{s['five_xx']:>6}{s['rate']*100:>6.1f}%  {str(s['status']):<24}"
              f"{s['p50_ms']:>8.0f}{s['p95_ms']:>8.0f}  {s['avg_upstream_ms']}")


def print_pool(evs, bin_s):
    errs = pool_errors(evs)
    bins = Counter(int(e["ts"] // bin_s) * bin_s for e in errs)
    print(f"pool-exhausted errors: {len(errs)} total, per {bin_s:g}s bin:")
    for b, n in sorted(bins.items()):
        print(f"  {b:.0f}  {n}")
    print("first lines:")
    for e in errs[:3]:
        print("  " + json.dumps(e))


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "gateway"
    evs = list(events(sys.stdin))
    if mode == "gateway":
        print_gateway(gateway_summary(evs))
    else:
        print_pool(evs, float(sys.argv[2]) if len(sys.argv) > 2 else 10)
