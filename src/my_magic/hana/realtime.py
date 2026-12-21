"""하나 사이드카 폴링 기반 실시간 시세 (키움 WS 대체).

키움 RealtimeClient.stream 과 동일 시그니처(RealtimeSource 계약)를 유지하되,
WS/LOGIN 절차 없이 사이드카 current_price 를 주기 폴링해 Tick 을 yield 한다.
10초급 폴링으로 충분하다는 설계 판정에 따른다.

codes 에 목록 대신 인자 없는 함수를 주면 라운드마다 다시 읽는다(dynamic_codes).
앱이 떠 있는 동안 DB 에 종목을 추가/제거해도 재시작 없이 다음 라운드부터 반영된다.
함수가 실패하면(DB 잠금 등) 직전 목록을 그대로 쓴다 — 목록 조회 실패로 피드가 끊기면 안 된다.

종료: asyncio.CancelledError(취소) 또는 GeneratorExit(소비측 break/aclose)로 자연 종료.
"""
from __future__ import annotations

import asyncio
import logging
from typing import AsyncIterator, Callable

log = logging.getLogger("my_magic.realtime")

from ..broker.models import Tick

__all__ = ["Tick", "PollingRealtimeClient"]


class PollingRealtimeClient:
    dynamic_codes = True   # stream(codes) 에 함수를 받아 라운드마다 다시 읽는다

    def __init__(self, client, interval: float = 10.0):
        self._client = client
        self._interval = interval
        # 복수종목 조회(current_prices)를 지원하면 라운드당 요청 1건으로 묶는다(키움 OCX).
        # 구 사이드카라 NotImplementedError 가 나면 그 뒤로는 종목별 조회만 쓴다.
        self._batch = callable(getattr(client, "current_prices", None))

    async def stream(self, codes: list[str] | Callable[[], list[str]]
                     ) -> AsyncIterator[Tick]:
        provider = codes if callable(codes) else None
        current: list[str] = [] if provider else list(codes)
        while True:
            if provider is not None:
                try:
                    current = list(provider())
                except Exception:
                    log.exception("종목 목록 재조회 실패 — 직전 목록(%d종목) 유지", len(current))
            quotes = None
            if self._batch and current:
                try:
                    quotes = self._client.current_prices(current)
                except NotImplementedError:
                    self._batch = False
                    log.warning("복수종목 시세 미지원(구 사이드카) — 종목별 조회로 전환")
            if quotes is not None:
                for q in quotes:
                    yield Tick(q.stock_code, q.price)
            else:
                for code in current:
                    quote = self._client.current_price(code)
                    yield Tick(code, quote.price)
            await asyncio.sleep(self._interval)
