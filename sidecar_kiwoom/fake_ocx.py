"""테스트/데모용 인메모리 OcxPort 구현. 금액은 KRW 원 정수."""
from __future__ import annotations

from typing import Optional


class FakeOcx:
    def __init__(self, prices: Optional[dict] = None,
                 balances: Optional[list] = None, *, logged_in: bool = True,
                 statuses: Optional[list] = None, deposit: int = 0,
                 account: Optional[dict] = None,
                 nxt_codes: Optional[list] = None,
                 charts: Optional[dict] = None,
                 names: Optional[dict] = None,
                 fundamentals: Optional[dict] = None,
                 transactions: Optional[list] = None,
                 flows: Optional[dict] = None):
        self.flows: dict = dict(flows or {})      # (code, kind) -> rows
        self.flow_calls: list = []
        self.transactions: list = list(transactions or [])
        self.fundamentals: dict = dict(fundamentals or {})
        self.names: dict = dict(names or {})
        self.nxt_codes: list = list(nxt_codes or [])
        self.charts: dict = dict(charts or {})
        self.prices: dict = dict(prices or {})
        self.balances: list = list(balances or [])
        self.logged_in: bool = logged_in
        self.statuses: list = list(statuses or [])
        self.deposit_amount: int = int(deposit)
        self.account_summary: dict = dict(account or {})
        self.orders: list = []
        self.cancels: list = []
        self._seq: int = 0

    def get_price(self, code: str) -> dict:
        p = self.prices.get(code, {})
        return {
            "price": int(p.get("price", 0)),
            "name": str(p.get("name", "")),
            "base_price": int(p.get("base_price", 0)),
        }

    def get_prices(self, codes) -> list[dict]:
        return [{"stock_code": c, **self.get_price(c)} for c in codes]

    def get_nxt_codes(self) -> list[str]:
        return list(self.nxt_codes)

    def get_transactions(self, start_date, end_date, *, gubun="1", code="",
                         currency="", product="0") -> list:
        return [r for r in self.transactions
                if start_date <= str(r.get("date", "")) <= end_date]

    def get_fundamentals(self, code: str) -> dict:
        return dict(self.fundamentals.get(code, {}))

    def get_flows(self, code, kind, *, start_date="", end_date="", unit="qty") -> list:
        self.flow_calls.append({"code": code, "kind": kind, "start_date": start_date,
                                "end_date": end_date, "unit": unit})
        return list(self.flows.get((code, kind), []))

    def get_names(self, codes) -> dict:
        """모르는 코드도 키는 남긴다 — 빠뜨리면 호출자가 짝을 어긋나게 맞춘다."""
        return {c: str(self.names.get(c, "")) for c in codes}

    def get_chart(self, code, kind, count, adjusted=True) -> list:
        return list(self.charts.get((code, kind), []))[-count:] if count else \
            list(self.charts.get((code, kind), []))

    def get_balance(self) -> list[dict]:
        return [
            {"stock_code": str(r["stock_code"]), "qty": int(r.get("qty", 0)),
             "avg_price": int(r.get("avg_price", 0))}
            for r in self.balances
        ]

    def get_deposit(self) -> int:
        return int(self.deposit_amount)

    def get_account(self) -> dict:
        base = {"deposit": 0, "deposit_d2": 0, "orderable": int(self.deposit_amount),
                "total_buy": 0, "total_eval": 0, "total_pnl": 0,
                "pnl_pct": 0.0, "est_asset": 0}
        base.update(self.account_summary)
        return base

    def _next_ord_no(self) -> str:
        self._seq += 1
        return f"F{self._seq:06d}"

    def place_order(self, code, side, qty, price, order_type, venue="KRX") -> dict:
        ordno = self._next_ord_no()
        self.orders.append({"code": code, "side": side, "qty": qty,
                            "price": price, "order_type": order_type,
                            "venue": venue, "ord_no": ordno})
        return {"ord_no": ordno, "return_code": 0, "return_msg": "정상"}

    def cancel_order(self, code, org_ord_no, qty, side, venue="KRX") -> dict:
        ordno = self._next_ord_no()
        self.cancels.append({"code": code, "org_ord_no": org_ord_no, "qty": qty,
                             "side": side, "venue": venue})
        return {"ord_no": ordno, "return_code": 0, "return_msg": "정상"}

    def get_order_status(self, *, start_date, end_date, code=None, fill_state="0",
                         exchange="%") -> list:
        self.last_status_exchange = exchange
        rows = self.statuses
        if code:
            rows = [r for r in rows if r.get("stock_code") == code]
        return list(rows)
