"""키움 OCX 사이드카 REST 클라이언트 (broker 인터페이스, 국내 KRW).

통화 경계: 국내는 원 1:1 — 하나(USD 센트 ×100)와 달리 변환하지 않는다.
사이드카 JSON 의 정수 원 값을 그대로 broker 모델에 담는다.
"""
from __future__ import annotations

import httpx

from ..broker.models import Holding, OrderResult, OrderStatus, Quote
from ..engine.models import OrderType


# 사이드카는 단일스레드로 요청을 직렬 처리하고, 키움 TR 레이트리밋 때문에 호출 전에
# 대기하기도 한다. 기동 직후 _prime 이 보유 종목을 연달아 조회하면 뒤쪽 종목은 앞 종목의
# TR 왕복 + 레이트리밋 대기를 모두 기다리므로, 3초로는 부족해 ReadTimeout 이 났다
# (2026-07-14 아침 010950). 사이드카가 진짜로 죽은 경우는 워치독(data_idle 120초)이 잡으므로
# 여기서 타임아웃을 짧게 유지할 이유가 없다.
DEFAULT_TIMEOUT = 15.0


class KiwoomOcxClient:
    def __init__(self, base_url: str, token: str, *, timeout: float = DEFAULT_TIMEOUT,
                 client: httpx.Client | None = None, venue_fn=None):
        self._base_url = base_url.rstrip("/")
        self._token = token
        # (code)->str|None. 주문 시점의 거래소 라우팅(KRX/SOR/NXT)을 종목별로 결정한다.
        # 인자 자체가 None 이면 venue 를 싣지 않아 사이드카 기본(KRX) — 연장시간 미사용.
        self._venue_fn = venue_fn
        # keep-alive 끔: 사이드카는 단일스레드 HTTP/1.0(연결당 1요청 후 종료)이라
        # 연결을 재사용하면 닫힌 소켓에 재요청 → "Server disconnected". 하나와 동일.
        self._http = client or httpx.Client(
            timeout=timeout, limits=httpx.Limits(max_keepalive_connections=0))

    @property
    def _headers(self) -> dict:
        return {"X-Kiwoom-Token": self._token}

    def current_price(self, stock_code: str) -> Quote:
        resp = self._http.get(f"{self._base_url}/price",
                              params={"code": stock_code}, headers=self._headers)
        resp.raise_for_status()
        d = resp.json()
        return Quote(
            stock_code=str(d.get("stock_code", stock_code)),
            price=int(d.get("price", 0)),
            name=str(d.get("name", "") or "").strip(),
            base_price=int(d.get("base_price", 0)),
        )

    def current_prices(self, codes: list[str]) -> list[Quote]:
        """여러 종목 시세를 사이드카 요청 한 번(키움 TR 1건)으로 받는다.

        /prices 가 없는 구 사이드카면 NotImplementedError — 폴링이 종목별 조회로 내려간다.
        """
        resp = self._http.get(f"{self._base_url}/prices",
                              params={"codes": ",".join(codes)}, headers=self._headers)
        if resp.status_code == 404:
            raise NotImplementedError("사이드카에 /prices 없음(구버전)")
        resp.raise_for_status()
        return [Quote(stock_code=str(d.get("stock_code", "")),
                      price=int(d.get("price", 0)),
                      name=str(d.get("name", "") or "").strip(),
                      base_price=int(d.get("base_price", 0)))
                for d in (resp.json().get("quotes") or [])]

    def balance(self) -> list[Holding]:
        resp = self._http.get(f"{self._base_url}/balance", headers=self._headers)
        resp.raise_for_status()
        rows = resp.json() or []
        return [
            Holding(stock_code=str(r["stock_code"]), qty=int(r.get("qty", 0)),
                    avg_price=int(r.get("avg_price", 0)))
            for r in rows
        ]

    def deposit(self) -> int:
        """예수금(주문가능 현금, 원). 원 1:1(하나의 /100 없음)."""
        resp = self._http.get(f"{self._base_url}/deposit", headers=self._headers)
        resp.raise_for_status()
        return int((resp.json() or {}).get("deposit", 0))

    def account(self) -> dict:
        """계좌 요약: 예수금/D+2/주문가능/총매입/총평가/평가손익/수익률/추정자산(원 1:1)."""
        resp = self._http.get(f"{self._base_url}/account", headers=self._headers)
        resp.raise_for_status()
        d = resp.json() or {}
        return {
            "deposit": int(d.get("deposit", 0)),
            "deposit_d2": int(d.get("deposit_d2", 0)),
            "orderable": int(d.get("orderable", 0)),
            "total_buy": int(d.get("total_buy", 0)),
            "total_eval": int(d.get("total_eval", 0)),
            "total_pnl": int(d.get("total_pnl", 0)),
            "pnl_pct": float(d.get("pnl_pct", 0.0)),
            "est_asset": int(d.get("est_asset", 0)),
        }

    def _order(self, side, code, qty, price, order_type):
        body = {"code": code, "side": side, "qty": qty, "order_type": order_type.name}
        # venue_fn 이 없으면 venue 를 아예 안 실어 사이드카 기본(KRX)으로 간다.
        # 연장시간 매매를 켤 때만 세션별 라우팅(NXT/SOR)을 주입한다.
        venue = self._venue_fn(code) if self._venue_fn else None
        if venue:
            body["venue"] = venue
        if price is not None and order_type != OrderType.MARKET:
            body["price"] = price     # 원 1:1(하나의 /100 없음)
        resp = self._http.post(f"{self._base_url}/order", json=body, headers=self._headers)
        resp.raise_for_status()
        d = resp.json()
        return OrderResult(str(d.get("ord_no", "")), int(d.get("return_code", 0)),
                           str(d.get("return_msg", "")))

    def nxt_codes(self) -> list[str]:
        """NXT 취급 종목코드. 연장시간(NXT 단독 세션) 주문 대상 판정용.

        미상장 종목 주문은 반드시 거부되고, 거부 1건당 사이드카가 10초 묶인다.
        """
        resp = self._http.get(f"{self._base_url}/nxt_codes", headers=self._headers)
        resp.raise_for_status()
        return [str(c) for c in resp.json().get("codes", [])]

    def transactions(self, *, start_date: str, end_date: str, gubun: str = "1",
                     code: str = "", currency: str = "",
                     product: str = "0") -> list[dict]:
        """위탁종합거래내역(OPW00015) — 입출금·배당·환전 등 계좌 현금 흐름.

        gubun: 0=전체 1=입출금 2=입출고 3=매매 4=매수 5=매도 6=입금 7=출금 F=환전
        조회기간은 **최대 1년**. 대량 조회라 장중엔 쓰지 않는다.
        """
        resp = self._http.get(
            f"{self._base_url}/transactions", headers=self._headers,
            params={"start": start_date, "end": end_date, "gubun": gubun,
                    "code": code, "currency": currency, "product": product})
        resp.raise_for_status()
        return list(resp.json().get("rows", []))

    def fundamentals(self, code: str) -> dict:
        """재무 항목(OPT10001). 값이 없으면 None — '0'과 구분해야 한다.

        시세와 같은 TR 이라 초당 요청 제한을 탄다. 다종목 수집은 호출자가 쉬어 가며.
        """
        resp = self._http.get(f"{self._base_url}/fundamentals",
                              headers=self._headers, params={"code": code})
        resp.raise_for_status()
        return resp.json()

    def names(self, codes: list[str], chunk: int = 200) -> dict[str, str]:
        """종목코드 → 종목명. TR 이 아니라 로컬 마스터 조회라 빠르다.

        `stock_names` 테이블엔 보유 종목만 있어서 후보 종목 이름을 못 채운다.
        URL 길이 때문에 chunk 단위로 나눠 부른다(600종목 × 7자 ≈ 4KB).
        """
        out: dict[str, str] = {}
        for i in range(0, len(codes), chunk):
            part = codes[i:i + chunk]
            resp = self._http.get(f"{self._base_url}/names", headers=self._headers,
                                  params={"codes": ",".join(part)})
            resp.raise_for_status()
            out.update({str(k): str(v) for k, v in resp.json().get("names", {}).items()})
        return out

    def chart(self, code: str, kind: str = "day", count: int = 600,
              adjusted: bool = True) -> list[dict]:
        """차트 행(과거→현재). kind='day'|'min5'.

        대량 조회라 장중엔 쓰지 않는다 — 사이드카가 단일스레드고 연속조회가 끊긴다.
        """
        resp = self._http.get(
            f"{self._base_url}/chart", headers=self._headers,
            params={"code": code, "kind": kind, "count": count,
                    "adjusted": "1" if adjusted else "0"})
        resp.raise_for_status()
        return list(resp.json().get("rows", []))

    def place_buy(self, code, qty, *, price=None, order_type=OrderType.MARKET):
        return self._order("BUY", code, qty, price, order_type)

    def place_sell(self, code, qty, *, price=None, order_type=OrderType.MARKET):
        return self._order("SELL", code, qty, price, order_type)

    def cancel(self, code, *, org_ord_no, qty, side, venue=""):
        # side 필수: 키움 취소유형은 3=매수취소 / 4=매도취소로 갈린다. 기본값을 두면
        # 매도 미체결을 매수취소로 보내 거부된다(기본값 BUY 로 인한 잠재 버그였음).
        # venue 는 원주문이 얹힌 거래소 — 모르면 사이드카가 조회로 해석한다(AUTO).
        body = {"code": code, "org_ord_no": org_ord_no, "qty": qty, "side": side}
        if venue:
            body["venue"] = venue
        resp = self._http.post(f"{self._base_url}/cancel", json=body,
                               headers=self._headers)
        resp.raise_for_status()
        d = resp.json()
        return OrderResult(str(d.get("ord_no", "")), int(d.get("return_code", 0)),
                           str(d.get("return_msg", "")))

    def order_status(self, *, start_date, end_date, code=None, fill_state="0"):
        params = {"start": start_date, "end": end_date, "fill_state": fill_state}
        if code:
            params["code"] = code
        resp = self._http.get(f"{self._base_url}/order_status", params=params,
                              headers=self._headers)
        resp.raise_for_status()
        # 방어: 사이드카가 개장 순간 등에 리스트가 아닌 것(dict/문자열)을 반환해도
        # 체결확인이 크래시(AttributeError: 'str'...)나지 않게 dict 행만 취한다.
        # 잘못된 응답은 '체결 없음'으로 처리 → 다음 스윕에서 재확인(안전).
        data = resp.json()
        rows = data if isinstance(data, list) else []
        return [
            OrderStatus(
                ordr_dt=str(r.get("ordr_dt", "")), ord_no=str(r.get("ord_no", "")),
                stock_code=str(r.get("stock_code", "")),
                order_qty=int(r.get("order_qty", 0)), filled_qty=int(r.get("filled_qty", 0)),
                fill_price=int(r.get("fill_price", 0)), remain_qty=int(r.get("remain_qty", 0)),
                status_code=str(r.get("status_code", "")),
                status_name=str(r.get("status_name", "")),
                reject_reason=str(r.get("reject_reason", "")))
            for r in rows if isinstance(r, dict)
        ]

    def close(self) -> None:
        self._http.close()
