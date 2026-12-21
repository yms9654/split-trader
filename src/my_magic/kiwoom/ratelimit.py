"""TR별 토큰버킷 레이트리밋 (~1req/s/TR)."""
from __future__ import annotations

import time
from typing import Callable


class TokenBucket:
    def __init__(self, rate: float, capacity: int, *,
                 now: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.rate = rate
        self.capacity = capacity
        self._now = now
        self._sleep = sleep
        self._tokens = float(capacity)
        self._last = now()

    def _refill(self) -> None:
        t = self._now()
        self._tokens = min(self.capacity, self._tokens + (t - self._last) * self.rate)
        self._last = t

    def acquire(self) -> None:
        self._refill()
        if self._tokens < 1.0:
            wait = (1.0 - self._tokens) / self.rate
            self._sleep(wait)
            self._refill()
        self._tokens -= 1.0


class RateLimiter:
    """api-id(TR)별로 독립 버킷을 둔다."""

    def __init__(self, rate: float = 1.0, capacity: int = 2, *,
                 now: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.rate = rate
        self.capacity = capacity
        self._now = now
        self._sleep = sleep
        self._buckets: dict[str, TokenBucket] = {}

    def acquire(self, api_id: str) -> None:
        b = self._buckets.get(api_id)
        if b is None:
            b = TokenBucket(self.rate, self.capacity, now=self._now, sleep=self._sleep)
            self._buckets[api_id] = b
        b.acquire()
