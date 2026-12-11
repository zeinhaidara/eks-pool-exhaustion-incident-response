"""A small blocking connection pool: max size, acquire timeout, active/idle/waiting counters."""
import threading
import time
from contextlib import contextmanager

import psycopg


class PoolExhausted(Exception):
    pass


class Pool:
    def __init__(self, dsn, maxsize):
        self.dsn, self.max = dsn, maxsize
        self.cv = threading.Condition()
        self.idle, self.active, self.waiting, self.total = [], 0, 0, 0

    def stats(self):
        with self.cv:
            return {"max": self.max, "active": self.active, "idle": len(self.idle), "waiting": self.waiting}

    def acquire(self, timeout):
        deadline = time.monotonic() + timeout
        with self.cv:
            self.waiting += 1
            try:
                while True:
                    if self.idle:
                        self.active += 1
                        return self.idle.pop()
                    if self.total < self.max:
                        self.total += 1
                        self.active += 1
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise PoolExhausted(
                            "PoolExhausted: cannot acquire connection from pool: pool exhausted "
                            f"(max={self.max} active={self.active} idle={len(self.idle)} waiting={self.waiting})"
                        )
                    self.cv.wait(remaining)
            finally:
                self.waiting -= 1
        try:  # open a new connection outside the lock
            return psycopg.connect(self.dsn)
        except Exception:
            with self.cv:
                self.total -= 1
                self.active -= 1
                self.cv.notify()
            raise

    def release(self, conn):
        try:
            conn.rollback()
        except Exception:
            conn.close()
            with self.cv:
                self.total -= 1
                self.active -= 1
                self.cv.notify()
            return
        with self.cv:
            self.active -= 1
            self.idle.append(conn)
            self.cv.notify()

    @contextmanager
    def connection(self, timeout):
        conn = self.acquire(timeout)
        try:
            yield conn
            conn.commit()
        finally:
            self.release(conn)
