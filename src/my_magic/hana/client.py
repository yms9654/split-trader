"""하나증권 사이드카 REST 클라이언트 (키움과 동일 인터페이스).

32bit 사이드카(localhost)를 동기 httpx 로 호출한다. IPC 계약(스펙 2):
  GET  /price?code=    -> {stock_code, price(USD), name, base_price(USD)}
  GET  /balance        -> [{stock_code, qty, avg_price(USD)}]
  POST /order          -> {ord_no, return_code, return_msg}
  POST /cancel         -> {ord_no, return_code, return_msg}

통화 경계: JSON 은 USD 소수, 엔진/모델은 정수 센트(×100).
  - 수신(price/base_price/avg_price): round(usd * 100) → 센트 int
  - 송신(order price): 센트 int → USD 소수(price / 100)
성공규약: return_code == 0. 이 클라이언트는 return_code != 0 이어도 예외를 던지지 않고
OrderResult 를 그대로 반환한다(판정은 소비측; 키움과 동일 규약).
"""
from __future__ import annotations

import httpx

from ..broker.models import Holding, OrderResult, OrderStatus, Quote
from ..engine.models import OrderType


def _usd_to_cents(usd) -> int:
    """USD 소수 → 정수 센트."""
    return round(float(usd) * 100)


# 키움과 동일 구조(단일스레드 직렬 처리 + TR 레이트리밋 대기) → 같은 여유가 필요.
# 자세한 배경은 kiwoom_ocx.client.DEFAULT_TIMEOUT 주석 참조.
DEFAULT_TIMEOUT = 15.0


class HanaClient:
    def __init__(self, base_url: str, token: str, *, timeout: float = DEFAULT_TIMEOUT,
                 client: httpx.Client | None = None):
        self._base_url = base_url.rstrip("/")
        self._token = token
        # 사이드카는 단일스레드+HTTP/1.0(연결당 1요청 후 종료 — RealOcx thread-affinity
        # 때문). httpx 가 연결을 재사용하면 서버가 이미 닫은 소켓에 써서
        # RemoteProtocolError("Server disconnected...") 가 난다 → keep-alive 를 끄고
        # 요청마다 새 연결(로컬 폴링이라 비용 무시).
        self._http = client or httpx.Client(
            timeout=timeout,
            limits=httpx.Limits(max_keepalive_connections=0))

    @property
    def _headers(self) -> dict:
        return {"X-Hana-Token": self._token}

    def current_price(self, stock_code: str) -> Quote:
        resp = self._http.get(f"{self._base_url}/price",
                              params={"code": stock_code},
                              headers=self._headers)
        resp.raise_for_status()
        data = resp.json()
        return Quote(
            stock_code=str(data.get("stock_code", stock_code)),
            price=_usd_to_cents(data.get("price", 0)),
            name=str(data.get("name", "") or "").strip(),
            base_price=_usd_to_cents(data.get("base_price", 0)),
        )

    def balance(self) -> list[Holding]:
        resp = self._http.get(f"{self._base_url}/balance", headers=self._headers)
        resp.raise_for_status()
        rows = resp.json() or []
        return [
            Holding(stock_code=str(r["stock_code"]),
                    qty=int(r.get("qty", 0)),
                    avg_price=_usd_to_cents(r.get("avg_price", 0)))
            for r in rows
        ]

    def account(self) -> dict:
        """계좌 요약: USD 소수 → 센트(×100) 변환. 수익률(pnl_pct)은 % float 그대로.

        **예수금도 온다.** 사이드카가 외화잔고 `OTS4201Q21` 의 USD 행에서
        deposit(FRCR_BLN_AMT) / deposit_d2(FRCR_PRSM_DACA) /
        orderable(OSTK_ORDR_PSBL_AMT) 를 읽고, 잔고 `OTS4201Q22` 합산으로
        총매입·총평가·평가손익·수익률을, 그 둘을 더해 추정자산까지 채운다
        (`sidecar_hana/hana_ocx_impl.py` 의 `_foreign_deposit_usd`·`get_account`).
        2026-09-19 실계좌 조회로 **7개 항목 전부 수신 확인**(금액은 기록하지 않는다).

        이 자리에 오래 **"하나는 예수금 TR 미제공"** 이라고 적혀 있었으나 오진이었다.
        원인은 `RequestTran` 의 `PreNext="1"` 로 빈 응답을 받은 것이고, 사이드카는
        `"0"` 으로 고쳐졌는데 이 주석만 남아 있었다. 그 결과 2026-09-19 에
        "미국은 현금 여력을 계산할 수 없다"는 잘못된 결론에 이를 뻔했다 —
        실제로는 주문가능금액이 정상 조회되어 차수당 금액 인상 가능 여부를
        정확히 판정할 수 있었다. **값이 안 나오면 API 한계로 단정하지 말 것**
        (`C:\\1Q OpenAPI\\Example\\MFC\\src\\OVStockOrdNewDlg.cpp` 의 입력값·
        RequestTran 인자와 1:1 대조).

        응답에 있는 키만 반환한다 — 브로커/TR 이 일부를 빠뜨려도 죽지 않게 하고,
        빠진 항목은 UI 에서 '—' 로 표시된다.
        """
        resp = self._http.get(f"{self._base_url}/account", headers=self._headers)
        resp.raise_for_status()
        d = resp.json() or {}
        out: dict = {}
        for k in ("deposit", "deposit_d2", "orderable", "total_buy",
                  "total_eval", "total_pnl", "est_asset"):
            if d.get(k) is not None:
                out[k] = _usd_to_cents(d[k])
        if d.get("pnl_pct") is not None:
            out["pnl_pct"] = float(d["pnl_pct"])
        return out

    def _order(self, side: str, stock_code: str, qty: int,
               price: int | None, order_type: OrderType) -> OrderResult:
        body: dict = {
            "code": stock_code,
            "side": side,
            "qty": qty,
            "order_type": order_type.name,
        }
        if price is not None and order_type != OrderType.MARKET:
            body["price"] = price / 100      # 센트 int → USD 소수
        resp = self._http.post(f"{self._base_url}/order", json=body,
                               headers=self._headers)
        resp.raise_for_status()
        return _to_order_result(resp.json())

    def place_buy(self, stock_code: str, qty: int, *, price: int | None = None,
                  order_type: OrderType = OrderType.MARKET) -> OrderResult:
        return self._order("BUY", stock_code, qty, price, order_type)

    def place_sell(self, stock_code: str, qty: int, *, price: int | None = None,
                   order_type: OrderType = OrderType.MARKET) -> OrderResult:
        return self._order("SELL", stock_code, qty, price, order_type)

    def order_status(self, *, start_date: str, end_date: str,
                     code: str | None = None,
                     fill_state: str = "0") -> list[OrderStatus]:
        """체결확인/주문내역 조회 (하나 전용, GET /order_status).

        fill_state: '0'전체/'1'체결/'2'미체결. fill_price 는 통화 경계 규약에 따라
        USD 소수 → 센트 int 로 변환한다.
        """
        params: dict = {"start": start_date, "end": end_date,
                        "fill_state": fill_state}
        if code:
            params["code"] = code
        resp = self._http.get(f"{self._base_url}/order_status",
                              params=params, headers=self._headers)
        resp.raise_for_status()
        rows = resp.json() or []
        return [
            OrderStatus(
                ordr_dt=str(r.get("ordr_dt", "")),
                ord_no=str(r.get("ord_no", "")),
                stock_code=str(r.get("stock_code", "")),
                order_qty=int(r.get("order_qty", 0)),
                filled_qty=int(r.get("filled_qty", 0)),
                fill_price=_usd_to_cents(r.get("fill_price", 0)),
                remain_qty=int(r.get("remain_qty", 0)),
                status_code=str(r.get("status_code", "")),
                status_name=str(r.get("status_name", "")),
                reject_reason=str(r.get("reject_reason", "")),
            )
            for r in rows
        ]

    def cancel(self, stock_code: str, *, org_ord_no: str, qty: int,
               side: str = "BUY") -> OrderResult:
        # 하나는 원주문번호로 방향을 알아 side 를 쓰지 않는다(계약 통일용 인자).
        body = {"code": stock_code, "org_ord_no": org_ord_no, "qty": qty}
        resp = self._http.post(f"{self._base_url}/cancel", json=body,
                               headers=self._headers)
        resp.raise_for_status()
        return _to_order_result(resp.json())

    def close(self) -> None:
        self._http.close()


def _to_order_result(data: dict) -> OrderResult:
    return OrderResult(
        ord_no=str(data.get("ord_no", "")),
        return_code=int(data.get("return_code", 0)),
        return_msg=str(data.get("return_msg", "")),
    )
