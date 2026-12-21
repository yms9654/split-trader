"""사이드카 OCX 포트 (구조적 인터페이스).

32bit 하나 OCX 구현(RealOcx)과 테스트용 FakeOcx 가 만족하는 최소 계약.
반환 값은 모두 **USD 소수(float)** 이다. 정수 센트 변환은 my_magic 측
HanaClient 경계에서 수행하며, 사이드카/OCX 는 USD 로만 다룬다.

순환 import 회피: 이 모듈은 어떤 구현체(fake/real)도 import 하지 않는다.
구현체는 이 Protocol 을 상속하지 않고 구조적으로만 만족한다(키움/하나 어댑터 관례와 동일).
"""
from __future__ import annotations

from typing import Optional, Protocol, runtime_checkable


@runtime_checkable
class OcxPort(Protocol):
    """하나 OCX 접근 계약. 모든 금액은 USD 소수."""

    #: 로그인/연결 상태 (GET /health 의 logged_in 에 노출)
    logged_in: bool

    def get_price(self, code: str) -> dict:
        """현재가 조회.

        반환: {"price": float, "name": str, "base_price": float}  (USD)
        """
        ...

    def get_balance(self) -> list[dict]:
        """잔고 조회.

        반환: [{"stock_code": str, "qty": int, "avg_price": float}, ...]  (USD)
        """
        ...

    def get_account(self) -> dict:
        """계좌 요약(USD). 총매입/총평가/평가손익/수익률.

        반환(USD 소수): {"total_buy": float, "total_eval": float,
            "total_pnl": float, "pnl_pct": float}. 예수금 등 미제공 키는 생략.
        """
        ...

    def place_order(self, code: str, side: str, qty: int,
                    price: Optional[float], order_type: str) -> dict:
        """주문 전송. side=BUY|SELL, order_type=LIMIT|MARKET, price 는 USD(시장가면 None).

        반환: {"ord_no": str, "return_code": int, "return_msg": str}
        """
        ...

    def cancel_order(self, code: str, org_ord_no: str, qty: int) -> dict:
        """취소 전송.

        반환: {"ord_no": str, "return_code": int, "return_msg": str}
        """
        ...

    def get_order_status(self, *, start_date: str, end_date: str,
                         code: Optional[str] = None,
                         fill_state: str = "0") -> list[dict]:
        """체결확인/주문내역 조회 (하나 OTS4296Q23).

        Args:
            start_date/end_date: 조회기간 YYYYMMDD(미국장 기준).
            code: 종목코드(OVRS_SMBL_CD). None/'' 이면 전체.
            fill_state: CNCS_NCNC_DCD. '0'전체/'1'체결/'2'미체결.

        반환(USD 소수): [{ordr_dt, ord_no, stock_code, order_qty, filled_qty,
            fill_price, remain_qty, status_code, status_name, reject_reason}, ...]
        """
        ...
