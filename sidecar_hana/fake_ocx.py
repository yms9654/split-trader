"""테스트/데모용 인메모리 OcxPort 구현.

가격/잔고 딕셔너리를 주입받아 반환하고, 주문/취소는 성공 dict 를 반환하면서
호출 이력을 self.orders / self.cancels 에 기록한다. 모든 금액은 USD 소수.
"""
from __future__ import annotations

from typing import Optional


class FakeOcx:
    """OcxPort 를 구조적으로 만족하는 인메모리 구현.

    Args:
        prices:   {code: {"price": USD, "name": str, "base_price": USD}}
        balances: [{"stock_code": str, "qty": int, "avg_price": USD}]
        logged_in: /health 에 노출할 로그인 상태.
    """

    def __init__(self, prices: Optional[dict] = None,
                 balances: Optional[list] = None,
                 statuses: Optional[list] = None, *, logged_in: bool = True,
                 account: Optional[dict] = None):
        self.prices: dict = dict(prices or {})
        self.balances: list = list(balances or [])
        self.statuses: list = list(statuses or [])
        self.logged_in: bool = logged_in
        self.account_summary: Optional[dict] = (
            dict(account) if account is not None else None)
        self.orders: list[dict] = []
        self.cancels: list[dict] = []
        self._seq = 0

    def _next_ord_no(self) -> str:
        self._seq += 1
        return f"F{self._seq:06d}"

    def get_price(self, code: str) -> dict:
        p = self.prices.get(code, {})
        return {
            "price": float(p.get("price", 0.0)),
            "name": str(p.get("name", "")),
            "base_price": float(p.get("base_price", 0.0)),
        }

    def get_balance(self) -> list[dict]:
        return [
            {"stock_code": str(b["stock_code"]),
             "qty": int(b["qty"]),
             "avg_price": float(b["avg_price"])}
            for b in self.balances
        ]

    def get_account(self) -> dict:
        """주입된 account 요약(USD). 미주입이면 잔고 합산으로 계산."""
        if self.account_summary is not None:
            return dict(self.account_summary)
        total_buy = sum(float(b.get("buy_amt", 0.0)) for b in self.balances)
        total_eval = sum(float(b.get("frcr_eval", 0.0)) for b in self.balances)
        pnl = total_eval - total_buy
        pct = round(pnl / total_buy * 100, 2) if total_buy else 0.0
        return {"total_buy": total_buy, "total_eval": total_eval,
                "total_pnl": pnl, "pnl_pct": pct}

    def place_order(self, code: str, side: str, qty: int,
                    price, order_type: str) -> dict:
        ord_no = self._next_ord_no()
        self.orders.append({
            "ord_no": ord_no, "code": code, "side": side,
            "qty": int(qty), "price": price, "order_type": order_type,
        })
        return {"ord_no": ord_no, "return_code": 0, "return_msg": "OK"}

    def cancel_order(self, code: str, org_ord_no: str, qty: int) -> dict:
        self.cancels.append({
            "code": code, "org_ord_no": org_ord_no, "qty": int(qty),
        })
        return {"ord_no": str(org_ord_no), "return_code": 0, "return_msg": "OK"}

    def get_order_status(self, *, start_date: str, end_date: str,
                         code: Optional[str] = None,
                         fill_state: str = "0") -> list[dict]:
        """주입된 self.statuses 를 code/fill_state 로 필터해 반환(USD 소수).

        fill_state: '1'=filled_qty>0(체결), '2'=remain_qty>0(미체결), 그 외=전체.
        """
        out: list[dict] = []
        for r in self.statuses:
            if code and str(r.get("stock_code", "")) != str(code):
                continue
            if fill_state == "1" and int(r.get("filled_qty", 0)) <= 0:
                continue
            if fill_state == "2" and int(r.get("remain_qty", 0)) <= 0:
                continue
            out.append({
                "ordr_dt": str(r.get("ordr_dt", "")),
                "ord_no": str(r.get("ord_no", "")),
                "stock_code": str(r.get("stock_code", "")),
                "order_qty": int(r.get("order_qty", 0)),
                "filled_qty": int(r.get("filled_qty", 0)),
                "fill_price": float(r.get("fill_price", 0.0)),
                "remain_qty": int(r.get("remain_qty", 0)),
                "status_code": str(r.get("status_code", "")),
                "status_name": str(r.get("status_name", "")),
                "reject_reason": str(r.get("reject_reason", "")),
            })
        return out
