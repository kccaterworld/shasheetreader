"""Per-IP upload limit over a sliding hour (spec §9.4), and finding the client's address."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable

WINDOW_S = 3600.0


class RateLimiter:
    def __init__(self, per_hour: int, clock: Callable[[], float] = time.monotonic):
        self.per_hour = per_hour
        self.clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str) -> float:
        """Count one hit for key. Returns 0 if allowed, else seconds until the next is allowed."""
        if self.per_hour <= 0:
            return 0.0
        now = self.clock()
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and now - hits[0] >= WINDOW_S:
                hits.popleft()
            if len(hits) >= self.per_hour:
                return max(1.0, WINDOW_S - (now - hits[0]))
            hits.append(now)
            # Forget idle clients so the table cannot grow without bound.
            if len(self._hits) > 10_000:
                for k in [k for k, v in self._hits.items() if not v or now - v[-1] >= WINDOW_S]:
                    del self._hits[k]
            return 0.0


def client_ip(peer: str | None, forwarded_for: str | None, hops: int) -> str:
    """The client's address, trusting X-Forwarded-For only as far as `hops` known proxies.

    Each proxy appends the address it received the request from, so the Nth entry from the
    right was written by the outermost of N trusted proxies; anything further left is whatever
    the client chose to send and cannot be trusted.
    """
    if hops > 0 and forwarded_for:
        chain = [a.strip() for a in forwarded_for.split(",") if a.strip()]
        if len(chain) >= hops:
            return chain[-hops]
    return peer or "unknown"
