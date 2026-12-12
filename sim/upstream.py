"""Fake upstream API. Modes: healthy | slow | flaky (rate = share of calls that hang)."""
import json
import random
import threading
import time

from sim.common import Handler, env_float, log, scaled, serve

state = {"mode": "healthy", "rate": 0.0}
rng = random.Random(42)
rng_lock = threading.Lock()
NORMAL = scaled(0.2)                                   # ~200 ms in production seconds
HANG = scaled(2 * env_float("UPSTREAM_TIMEOUT", 10))   # outlives any client timeout


def hangs():
    if state["mode"] == "slow":
        return True
    if state["mode"] == "flaky":
        with rng_lock:
            return rng.random() < state["rate"]
    return False


class H(Handler):
    def do_GET(self):
        if self.path == "/control":
            return self.reply(200, state)
        if self.path == "/enrich":
            time.sleep(HANG if hangs() else NORMAL)
            return self.reply(200, {"score": 0.9})
        self.reply(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/control":
            return self.reply(404, {"error": "not found"})
        req = json.loads(self.read_body() or b"{}")
        state["mode"] = req.get("mode", state["mode"])
        state["rate"] = float(req.get("rate", state["rate"]))
        log("upstream", "INFO", "mode changed", **state)
        self.reply(200, state)


if __name__ == "__main__":
    serve(H)
