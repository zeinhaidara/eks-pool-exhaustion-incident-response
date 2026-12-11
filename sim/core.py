"""Backend for the healthy gateway routes."""
import time

from sim.common import Handler, scaled, serve


class H(Handler):
    def do_GET(self):
        time.sleep(scaled(0.2))
        self.reply(200, {"route": self.path, "ok": True})


if __name__ == "__main__":
    serve(H)
