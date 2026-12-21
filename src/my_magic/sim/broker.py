"""SimBroker / SimRealtime — SimMarket에 대한 브로커·시세 뷰.

- SimBroker: broker.protocol.BrokerClient 계약 구현. 트레이더가 호출.
  place_*는 오더북에 접수(즉시 return_code=0)하되 '접수 성공 ≠ 체결'.
  balance()는 SimMarket의 '실제 체결분'만 반영 → DB와 대조해 체결확인 갭을 드러낸다.
- SimRealtime: broker.protocol.RealtimeSource 계약 구현. 시나리오 tick을 async yield.
  각 tick을 yield하기 직전에 SimMarket을 전진(현재가 갱신+잔류주문 체결)시킨다.

kiwoom/hana 어댑터를 import 하지 않는다(단방향 의존).
"""
from __future__ import annotations

from typing import AsyncIterator, Optional

from ..broker.models import Holding, OrderResult, OrderStatus, Quote, Tick
from ..engine.models import Action, OrderType
from .market import SimMarket


class SimBroker:
    """BrokerClient 구현. SimMarket을 백엔드로 사용."""

    def __init__(self, market: SimMarket):
        self.market = market

    def current_price(self, stock_code: str) -> Quote:
        return Quote(stock_code, self.market.current_price)

    def balance(self) -> list[Holding]:
        return self.market.balance()

    def place_buy(self, stock_code: str, qty: int, *,
                  price: Optional[int] = None,
                  order_type: OrderType = OrderType.MARKET) -> OrderResult:
        ord_no = self.market.submit_order(stock_code, Action.BUY, qty, price, order_type)
        return OrderResult(ord_no, 0, "접수")

    def place_sell(self, stock_code: str, qty: int, *,
                   price: Optional[int] = None,
                   order_type: OrderType = OrderType.MARKET) -> OrderResult:
        ord_no = self.market.submit_order(stock_code, Action.SELL, qty, price, order_type)
        return OrderResult(ord_no, 0, "접수")

    def cancel(self, stock_code: str, *, org_ord_no: str, qty: int,
               side: str = "BUY") -> OrderResult:
        # 시뮬레이터는 주문번호로 오더북에서 제거한다(계약 통일용 인자).
        self.market.cancel(org_ord_no)
        return OrderResult(org_ord_no, 0, "취소")

    def order_status(self, *, start_date: str, end_date: str,
                     code: Optional[str] = None,
                     fill_state: str = "0") -> list[OrderStatus]:
        """체결확인 조회. SimMarket 오더북/체결을 OrderStatus 로. 날짜 인자 무시."""
        return self.market.order_status()

    def close(self) -> None:
        pass


class SimRealtime:
    """RealtimeSource 구현. SimMarket.ticks를 async로 흘려보낸다."""

    def __init__(self, market: SimMarket):
        self.market = market

    async def stream(self, codes: list[str]) -> AsyncIterator[Tick]:
        for price in self.market.ticks:
            # 스펙 §4.1 1·2단계: 현재가 갱신 + 잔류주문 체결(이 tick 전달 '전').
            self.market.advance(price)
            # 3단계: run_stream이 이 tick을 트레이더에 전달 → 신규 주문은 다음 tick부터 판정.
            yield Tick(self.market.code, price)
