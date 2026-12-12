"""Open-loop load generator. Rates are per production second, multiplied by TIME_SCALE.
Default: endless load on the ingest route plus two healthy routes, through the gateway.
--once: fixed-duration run against one target, prints a JSON report (used by the canary gate)."""
import argparse
import asyncio
import collections
import json
import os
import time
from collections import Counter

from sim.common import TIME_SCALE, scaled

ROUTES = [
    ("POST", "/api/v1/ingest", float(os.environ.get("INGEST_RPS", "6"))),
    ("GET", "/api/v1/status", 1.5),
    ("GET", "/api/v1/items", 1.5),
]


async def request(host, port, method, path, timeout):
    start = time.monotonic()
    try:
        async def go():
            reader, writer = await asyncio.open_connection(host, port)
            body = b'{"payload":"x"}' if method == "POST" else b""
            writer.write(f"{method} {path} HTTP/1.0\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
            await writer.drain()
            head = await reader.readline()
            await reader.read()
            writer.close()
            return int(head.split()[1])
        status = await asyncio.wait_for(go(), timeout)
    except Exception:  # noqa: BLE001
        status = 0
    return status, (time.monotonic() - start) * 1000, time.monotonic()


async def get_json(host, port, path):
    reader, writer = await asyncio.open_connection(host, port)
    writer.write(f"GET {path} HTTP/1.0\r\n\r\n".encode())
    raw = await reader.read()
    writer.close()
    return json.loads(raw.split(b"\r\n\r\n", 1)[1])


async def poll_pool(host, port, t0, stop, samples):
    while time.monotonic() < stop:
        try:
            samples.append((time.monotonic() - t0, (await get_json(host, port, "/metrics"))["pool"]))
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(scaled(1))


async def drive(host, port, method, path, rate, stop, results, timeout):
    interval, nxt, tasks = 1.0 / rate, time.monotonic(), set()
    while time.monotonic() < stop:
        t = asyncio.create_task(request(host, port, method, path, timeout))
        tasks.add(t)
        t.add_done_callback(lambda d: (tasks.discard(d), results.append(d.result())))
        nxt += interval
        await asyncio.sleep(max(0, nxt - time.monotonic()))
    await asyncio.gather(*tasks)


def report(results, t0, samples=(), window=0):
    # Like a real analysis window: only responses that completed inside the window are visible.
    if window:
        results = [r for r in results if r[2] <= t0 + scaled(window)]
    codes = Counter(s for s, _, _ in results)
    lat = sorted(ms for _, ms, _ in results)
    total = len(results)
    bad = [done - t0 for s, _, done in results if s == 0 or s >= 500]
    full = [t for t, p in samples if p["active"] >= p["max"]]
    gate = [t for t, p in samples if p["active"] > 0.8 * p["max"]]
    return {"requests": total, "status": dict(codes), "window_s": window,
            "error_rate": round(sum(1 for s, _, _ in results if s == 0 or s >= 500) / max(total, 1), 3),
            "p95_ms": round(lat[int(0.95 * (total - 1))], 1) if lat else None,
            "saturation": round(max((p["active"] / p["max"] for _, p in samples), default=0), 2),
            "max_waiting": max((p["waiting"] for _, p in samples), default=0),
            "fill_s": round(min(full) * TIME_SCALE, 1) if full else None,
            "gate_s": round(min(gate) * TIME_SCALE, 1) if gate else None,
            "first_error_s": round(min(bad) * TIME_SCALE, 1) if bad else None}


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", default="gateway:8080")
    ap.add_argument("--once", type=float, help="duration in production seconds; ingest route only")
    ap.add_argument("--smoke", type=int, help="N sequential requests (naive post-deploy smoke test)")
    ap.add_argument("--ingest-share", type=float, default=1.0, help="share of the ingest rate to send")
    args = ap.parse_args()
    host, port = args.target.split(":")
    timeout = scaled(90)
    if args.smoke:
        results = [await request(host, int(port), "POST", "/api/v1/ingest", timeout) for _ in range(args.smoke)]
        print(json.dumps(report(results, 0)))
        return
    if args.once:
        results, samples, t0 = [], [], time.monotonic()
        rate = ROUTES[0][2] * args.ingest_share * TIME_SCALE
        stop = t0 + scaled(args.once)
        await asyncio.gather(
            drive(host, int(port), "POST", "/api/v1/ingest", rate, stop, results, timeout),
            poll_pool(host, int(port), t0, stop, samples))
        print(json.dumps(report(results, t0, samples, args.once)))
        return
    results = collections.deque(maxlen=100)   # endless mode keeps no history
    stop = time.monotonic() + 10 ** 9
    await asyncio.gather(*(drive(host, int(port), m, p, r * TIME_SCALE, stop, results, timeout) for m, p, r in ROUTES))


asyncio.run(main())
