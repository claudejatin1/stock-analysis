"""Client-side limits that stay inside Groww's documented per-type rate limits."""

from __future__ import annotations

import threading
import time
from collections import deque

# (per second, per minute), https://groww.in/trade-api/docs/python-sdk
LIMITS = {"auth": (5, 30), "orders": (10, 250), "live": (10, 300), "data": (20, 500)}


class RateLimiter:
    def __init__(self, limits: dict[str, tuple[int, int]] = LIMITS, clock=time.monotonic, sleep=time.sleep):
        self._limits = limits
        self._calls: dict[str, deque[float]] = {k: deque() for k in limits}
        self._lock = threading.Lock()
        self._clock, self._sleep = clock, sleep
        self.waits = 0  # times a call was held back
        self.events: deque[dict] = deque(maxlen=50)  # 429s Groww sent anyway
        self._blocked_until: dict[str, float] = {}

    def acquire(self, kind: str) -> None:
        per_sec, per_min = self._limits[kind]
        while True:
            with self._lock:
                now = self._clock()
                calls = self._calls[kind]
                while calls and now - calls[0] >= 60:
                    calls.popleft()
                wait = self._blocked_until.get(kind, 0) - now
                if len(calls) >= per_min:
                    wait = max(wait, 60 - (now - calls[0]))
                if len(calls) >= per_sec:
                    wait = max(wait, 1 - (now - calls[-per_sec]))
                if wait <= 0:
                    calls.append(now)
                    return
                self.waits += 1
            self._sleep(min(wait, 5) + 0.005)

    def penalize(self, kind: str, seconds: float) -> None:
        """Groww answered 429: hold every call of this type for a while."""
        with self._lock:
            self._blocked_until[kind] = max(self._blocked_until.get(kind, 0), self._clock() + seconds)
            self.events.append({"time": time.time(), "type": kind, "pause_seconds": seconds})

    def usage(self) -> dict:
        with self._lock:
            now = self._clock()
            return {
                k: {
                    "last_minute": sum(1 for t in self._calls[k] if now - t < 60),
                    "per_minute": self._limits[k][1],
                    "per_second": self._limits[k][0],
                }
                for k in self._limits
            }
