"""사이드카 OCX 포트(구조적 인터페이스). 금액은 KRW 원 정수."""
from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class OcxPort(Protocol):
    logged_in: bool

    def get_price(self, code: str) -> dict:
        """반환: {"price": int, "name": str, "base_price": int}  (원)"""
        ...

    def get_prices(self, codes: list) -> list:
        """복수종목 시세(TR 1건). 반환: 요청 순서대로 [{"stock_code", "price", "name", "base_price"}, ...]"""
        ...

    def get_nxt_codes(self) -> list[str]:
        """NXT(넥스트레이드) 취급 종목코드 목록. 연장시간 주문 대상 판정용."""
        ...

    def get_chart(self, code: str, kind: str, count: int,
                  adjusted: bool = True) -> list[dict]:
        """차트 행 [{ts, open, high, low, close, volume}, ...] (과거→현재)."""
        ...

    def get_flows(self, code: str, kind: str, *, start_date: str = "",
                  end_date: str = "", unit: str = "qty") -> list[dict]:
        """수급 일별 행 [{date, ...}] (과거→현재). kind=investor|short|credit|foreign
        (필드는 flowspec.FLOW_FIELDS). start_date 가 있으면 그 이후만."""
        ...

    def get_balance(self) -> list[dict]:
        """반환: [{"stock_code": str, "qty": int, "avg_price": int}, ...]  (원)"""
        ...

    def get_deposit(self) -> int:
        """반환: 예수금(주문가능 현금, 원)."""
        ...

    def get_account(self) -> dict:
        """반환(원): {deposit, deposit_d2, orderable, total_buy, total_eval,
        total_pnl(부호), pnl_pct(float), est_asset}. 계좌 요약."""
        ...

    def place_order(self, code: str, side: str, qty: int,
                    price, order_type: str, venue: str = "KRX") -> dict:
        """side=BUY|SELL, order_type=LIMIT|MARKET, price 는 원(시장가면 None).
        venue=KRX|SOR|NXT (거래소 라우팅, 기본 KRX).
        반환: {"ord_no": str, "return_code": int, "return_msg": str}"""
        ...

    def cancel_order(self, code: str, org_ord_no: str, qty: int,
                     side: str, venue: str = "KRX") -> dict:
        """side=BUY|SELL 필수(KRX 취소유형이 3/4 로 갈림), venue=KRX|SOR|NXT.
        반환: {"ord_no": str, "return_code": int, "return_msg": str}"""
        ...

    def get_order_status(self, *, start_date: str, end_date: str,
                         code=None, fill_state: str = "0",
                         exchange: str = "%") -> list[dict]:
        """반환(원): [{ordr_dt, ord_no, stock_code, order_qty, filled_qty,
            fill_price, remain_qty, status_code, status_name, reject_reason}, ...]"""
        ...
