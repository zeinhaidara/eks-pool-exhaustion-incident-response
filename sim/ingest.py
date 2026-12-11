"""Ingest service. APP_VERSION selects the handler in sim/versions/."""
import faulthandler
import http.client
import importlib
import json
import os
import signal
import time
import uuid

from sim.common import Handler, env_float, log, scaled, serve
from sim.pool import Pool, PoolExhausted

VERSION = os.environ.get("APP_VERSION", "v2.4.1")
impl = importlib.import_module("sim.versions." + VERSION.replace(".", "_"))
faulthandler.register(signal.SIGUSR1, all_threads=True)   # thread dump, like jcmd Thread.print


class Ctx:
    scaled = staticmethod(scaled)

    def __init__(self):
        self.pool = Pool(os.environ["DB_DSN"], int(os.environ.get("POOL_MAX", "20")))
        self.acquire_timeout = scaled(env_float("ACQUIRE_TIMEOUT", 29.4))
        self.upstream_timeout = scaled(env_float("UPSTREAM_TIMEOUT", 10))

    def db(self, timeout=None):
        return self.pool.connection(timeout or self.acquire_timeout)

    @staticmethod
    def as_json(value):
        return None if value is None else json.dumps(value)

    def fetch_upstream(self):
        conn = http.client.HTTPConnection(os.environ.get("UPSTREAM_HOST", "upstream"), 8080,
                                          timeout=self.upstream_timeout)
        try:
            conn.request("GET", "/enrich")
            return json.loads(conn.getresponse().read())
        finally:
            conn.close()


ctx = Ctx()


class H(Handler):
    def do_GET(self):
        if self.path == "/health":
            return self.reply(200, {"ok": True})
        if self.path == "/metrics":
            return self.reply(200, {"version": VERSION, "pool": ctx.pool.stats()})
        self.reply(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/api/v1/ingest":
            return self.reply(404, {"error": "not found"})
        start = time.monotonic()
        try:
            body = json.loads(self.read_body() or b"{}")
        except ValueError:
            body = {}
        item = {"key": body.get("key") or uuid.uuid4().hex}
        try:
            result, status = impl.ingest(ctx, item), 200
        except PoolExhausted as exc:
            result, status = {"error": "pool exhausted"}, 500
            err = str(exc)
        except Exception as exc:  # noqa: BLE001
            result, status = {"error": "internal"}, 500
            err = f"{type(exc).__name__}: {exc}"
        ms = round((time.monotonic() - start) * 1000, 1)
        if status == 200:
            log("ingest", "INFO", "ingest ok", route="/api/v1/ingest", status=status, request_ms=ms, version=VERSION)
        else:
            log("ingest", "ERROR", err, route="/api/v1/ingest", status=status, request_ms=ms, version=VERSION,
                **ctx.pool.stats())
        self.reply(status, result)


if __name__ == "__main__":
    log("ingest", "INFO", "starting", version=VERSION, **ctx.pool.stats(),
        acquire_timeout_s=ctx.acquire_timeout, upstream_timeout_s=ctx.upstream_timeout)
    serve(H)
