"""Gateway: routes /api/v1/ingest to the ingest replicas, everything else to core.
Enforces a timeout (GATEWAY_TIMEOUT, production seconds) and writes JSON access logs."""
import http.client
import itertools
import socket
import time

from sim.common import Handler, env_float, log, scaled, serve

TIMEOUT = scaled(env_float("GATEWAY_TIMEOUT", 30))
_rr = itertools.count()
_cache = {}


def pick(name):
    now = time.monotonic()
    hit = _cache.get(name)
    if not hit or now - hit[0] > 1:
        addrs = sorted({a[4][0] for a in socket.getaddrinfo(name, 8080, socket.AF_INET, socket.SOCK_STREAM)})
        _cache[name] = hit = (now, addrs)
    return hit[1][next(_rr) % len(hit[1])]


class H(Handler):
    def proxy(self):
        start = time.monotonic()
        path = self.path.split("?")[0]
        backend = "ingest" if path.startswith("/api/v1/ingest") else "core"
        body = self.read_body()
        up_status, addr, data = None, None, b'{"error":"bad gateway"}'
        status = 502
        up_start = time.monotonic()
        try:
            addr = pick(backend)
            conn = http.client.HTTPConnection(addr, 8080, timeout=TIMEOUT)
            conn.request(self.command, self.path, body or None)
            resp = conn.getresponse()
            data, up_status = resp.read(), resp.status
            status = up_status
        except TimeoutError:
            status, data = 504, b'{"error":"upstream timed out"}'
        except OSError:
            pass
        up_ms = round((time.monotonic() - up_start) * 1000, 1)
        try:
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass
        log("gateway", "INFO", "access", method=self.command, route=path, status=status,
            request_time_ms=round((time.monotonic() - start) * 1000, 1),
            upstream_response_time_ms=up_ms, upstream_status=up_status, upstream_addr=addr)

    do_GET = do_POST = proxy


if __name__ == "__main__":
    log("gateway", "INFO", "starting", timeout_s=TIMEOUT)
    serve(H)
