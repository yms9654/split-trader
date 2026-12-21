"""스레드 안전 최근가 캐시.

WS 수신 스레드가 쓰고 UI 스레드가 읽으므로 Lock으로 보호한다.
외부 의존이 없는 순수 자료구조.
"""
from __future__ import annotations

import threading


class PriceCache:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._prices: dict[str, int] = {}

    def set(self, code: str, price: int) -> None:
        with self._lock:
            self._prices[code] = price

    def get(self, code: str) -> int | None:
        with self._lock:
            return self._prices.get(code)

    def snapshot(self) -> dict[str, int]:
        """현재 캐시의 복사본. 반환값 변경은 내부에 영향 없음."""
        with self._lock:
            return dict(self._prices)
