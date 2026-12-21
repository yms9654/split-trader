"""브로커 어댑터 구조적 인터페이스 (문서화 목적, typing.Protocol).

키움/하나 클라이언트가 만족해야 하는 최소 계약을 명세한다.
runtime_checkable 이라 isinstance 로 구조 확인이 가능하나, 정적 문서화가 주 목적이다.

순환 import 회피: 이 모듈은 어댑터(kiwoom/hana)를 import 하지 않는다.
"""
from __future__ import annotations

from typing import AsyncIterator, Optional, Protocol, runtime_checkable

from ..engine.models import OrderType
from .models import Holding, OrderResult, OrderStatus, Quote, Tick


@runtime_checkable
class BrokerClient(Protocol):
    """동기 주문/조회 클라이언트 계약 (kiwoom.KiwoomClient / hana.HanaClient)."""

    def current_price(self, stock_code: str) -> Quote: ...

    def balance(self) -> list[Holding]: ...

    def place_buy(self, stock_code: str, qty: int, *,
                  price: Optional[int] = None,
                  order_type: OrderType = OrderType.MARKET) -> OrderResult: ...

    def place_sell(self, stock_code: str, qty: int, *,
                   price: Optional[int] = None,
                   order_type: OrderType = OrderType.MARKET) -> OrderResult: ...

    def cancel(self, stock_code: str, *, org_ord_no: str,
               qty: int, side: str) -> OrderResult:
        """미체결 주문 취소. side=BUY|SELL 은 **필수**.

        키움 OCX 는 취소유형이 매수취소(3)/매도취소(4)로 갈려 원주문 방향을 알아야
        한다(SOR/NXT 는 13/23 공통). REST 브로커(하나·키움 REST)는 원주문번호만으로
        방향을 알아 side 를 쓰지 않지만, 계약을 하나로 두어 호출자가 항상 넘기게 한다.
        """
        ...

    def order_status(self, *, start_date: str, end_date: str,
                     code: Optional[str] = None,
                     fill_state: str = "0") -> list[OrderStatus]:
        """일자 범위의 주문 상태(체결/미체결) 목록. 체결확인 폴링의 조회 계약.

        트레이더는 start_date=end_date=<오늘 YYYYMMDD>로 1회 호출해 전 종목 정합.
        하나 어댑터는 이미 이 시그니처를 구현(무수정 호환). fill_state '0'전체.
        """
        ...

    def close(self) -> None: ...


@runtime_checkable
class RealtimeSource(Protocol):
    """실시간 시세 소스 계약. codes 를 구독해 Tick 을 async 로 yield."""

    def stream(self, codes: list[str]) -> AsyncIterator[Tick]: ...
