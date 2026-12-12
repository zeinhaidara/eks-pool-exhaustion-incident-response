"""Open-loop load generator. Rates are per production second, multiplied by TIME_SCALE.
Default: endless load on the ingest route plus two healthy routes, through the gateway.
--once: fixed-duration run against one target, prints a JSON report (used by the canary gate)."""
import argparse
import asyncio
import collections
import json
import os
import socket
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


async def drive(host, port, method, path, rate, stop, results, timeout, on_done=None):
    interval, nxt, tasks = 1.0 / rate, time.monotonic(), set()
    while time.monotonic() < stop:
        t = asyncio.create_task(request(host, port, method, path, timeout))
        tasks.add(t)
        t.add_done_callback(lambda d: (tasks.discard(d), results.append(d.result()), on_done and on_done(path, d.result()[0])))
        nxt += interval
        await asyncio.sleep(max(0, nxt - time.monotonic()))
    await asyncio.gather(*tasks)


class Live:
    """What the live view shows: per-second request counts, replica pool state, version changes."""
    def __init__(self):
        self.sec, self.replicas, self.version, self.events = {}, [], None, []

    def record(self, path, status):
        b = self.sec.setdefault(int(time.time()), [0, 0, 0, 0])
        i = 0 if path.endswith("/ingest") else 2
        b[i] += 1
        b[i + 1] += status >= 500

    def state(self):
        now = int(time.time())
        self.sec = {k: v for k, v in self.sec.items() if k > now - 150}
        return {"now": now, "version": self.version, "replicas": self.replicas, "events": self.events[-6:],
                "series": [[t, *self.sec.get(t, [0, 0, 0, 0])] for t in range(now - 90, now)]}


async def watch(live):
    """Once a second: read every ingest replica's /metrics; note when the running version changes."""
    while True:
        try:
            infos = await asyncio.get_running_loop().getaddrinfo("ingest", 8080, type=socket.SOCK_STREAM)
            got = await asyncio.gather(*(asyncio.wait_for(get_json(a, 8080, "/metrics"), 0.8)
                                         for a in sorted({i[4][0] for i in infos})), return_exceptions=True)
            live.replicas = [g for g in got if isinstance(g, dict)]
            top = Counter(r["version"] for r in live.replicas).most_common(1)
            if top and top[0][0] != live.version:
                if live.version:
                    live.events.append({"t": time.time(), "from": live.version, "to": top[0][0]})
                live.version = top[0][0]
        except OSError:
            pass
        await asyncio.sleep(1)


async def serve_live(live, port=8090):
    page = os.path.join(os.path.dirname(__file__), "live.html")

    async def handle(reader, writer):
        path = (await reader.readline()).decode().split(" ")[1:2] or ["/"]
        while (await reader.readline()).strip():
            pass
        if path[0].startswith("/state"):
            body, kind = json.dumps(live.state()).encode(), "application/json"
        else:
            body, kind = open(page, "rb").read(), "text/html"
        writer.write(f"HTTP/1.0 200 OK\r\nContent-Type: {kind}\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
        await writer.drain()
        writer.close()
    return await asyncio.start_server(handle, "0.0.0.0", port)


def report(results, t0, samples=(), window=0):
    # Like a real analysis window: only responses that completed inside the window are visible.
    if window:
        results = [r for r in results if r[2] <= t0 + scaled(window)]
    codes = Counter(s for s, _, _ in results)
    lat = sorted(ms for _, ms, _ in results)
    total = len(results)
    bad = [done - t0 for s, _, done in results if s == 0 or s >= 500]
    full = [t for t, p in samples if p["active"] >= p["max"]]
    return {"requests": total, "status": dict(codes), "window_s": window,
            "error_rate": round(sum(1 for s, _, _ in results if s == 0 or s >= 500) / max(total, 1), 3),
            "p95_ms": round(lat[int(0.95 * (total - 1))], 1) if lat else None,
            "saturation": round(max((p["active"] / p["max"] for _, p in samples), default=0), 2),
            "max_waiting": max((p["waiting"] for _, p in samples), default=0),
            "fill_s": round(min(full) * TIME_SCALE, 1) if full else None,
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
    live = Live()
    live.server = await serve_live(live)   # keep a reference or the listener is garbage-collected
    await asyncio.gather(watch(live), *(drive(host, int(port), m, p, r * TIME_SCALE, stop, results, timeout, live.record)
                                        for m, p, r in ROUTES))


asyncio.run(main())
