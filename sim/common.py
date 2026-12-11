"""Shared helpers: time scaling, JSON logs, a tiny threaded HTTP server."""
import json
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TIME_SCALE = float(os.environ.get("TIME_SCALE", "1"))
POD = socket.gethostname()
_log_lock = threading.Lock()


def env_float(name, default):
    return float(os.environ.get(name, default))


def scaled(seconds):
    """Durations are configured in 'production seconds'; TIME_SCALE=10 runs them 10x faster."""
    return seconds / TIME_SCALE


def log(svc, level, msg, **fields):
    line = {"ts": round(time.time(), 3), "level": level, "svc": svc, "pod": POD, "msg": msg, **fields}
    with _log_lock:
        print(json.dumps(line), flush=True)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 2048
    allow_reuse_address = True


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *args):
        pass

    def reply(self, code, obj):
        body = json.dumps(obj).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # client (the gateway) already gave up

    def read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""


def serve(handler, port=8080):
    Server(("0.0.0.0", port), handler).serve_forever()
