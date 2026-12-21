"""키움 REST 클라이언트 (현재가/잔고/주문)."""
from __future__ import annotations

import httpx

from ..broker.models import OrderStatus
from ..config.settings import Settings
from ..engine.models import OrderType
from .auth import TokenManager, issue_token
from .models import Holding, KiwoomError, OrderResult, Quote
from .ratelimit import RateLimiter

# trde_tp: 매매구분 코드 (라이브로 실측 확정)
_TRDE_TP = {OrderType.LIMIT: "0", OrderType.MARKET: "3"}

# --- 체결/미체결 조회 TR (best-effort) ---
# 주의: 아래 api-id·응답 필드명은 키움 문서 기준 추정치다. 모의서버/실서버
# 장중 실측으로 확정 필요(주문 TR과 동일한 검증 패턴). 로직·타입은 sim 으로 검증하고
# 실응답은 tests/integration/test_kiwoom_live.py 의 live 마커로 확인한다.
#
# ⚠ TR 계열 리스크(장중 실측 시 반드시 확인): ka10075 는 키움 '미체결'(잔량 있는 주문)
#    조회 계열일 가능성이 높다. 그렇다면 '전량체결'된 주문은 이 응답에서 빠져(remain 0 →
#    더 이상 미체결 아님) confirm_fills 의 전량체결 커밋(remain_qty==0 & filled_qty>0)이
#    영영 발화하지 못한다. 트레이더는 qry_tp=fill_state='0'(전체)로 호출하므로, 이 TR 이
#    'qry_tp=0 → 체결분 포함 전체'를 반환하는지 반드시 검증하라. 아니라면 체결내역 조회
#    TR(예: ka10076 계열)로 교체하거나 미체결/체결 두 TR 을 합성해야 한다.
_ORDER_STATUS_PATH = "/api/dostk/acnt"      # 계정계 경로 (실측 확정 필요)
_ORDER_STATUS_API_ID = "ka10075"            # 미체결/체결 조회 (실측 확정 필요 — 위 TR 계열 리스크)
_OS_ROWS_KEY = "oso"                        # 응답 행 리스트 키 (실측 확정 필요)
# OrderStatus 필드 ← 키움 응답 필드 (실측 확정 필요)
_OS_F_ORDR_DT = "ord_dt"
_OS_F_ORD_NO = "ord_no"
_OS_F_STOCK = "stk_cd"
_OS_F_ORDER_QTY = "ord_qty"
_OS_F_FILLED_QTY = "cntr_qty"               # 체결수량
_OS_F_REMAIN_QTY = "oso_qty"                # 미체결수량
_OS_F_FILL_PRICE = "cntr_uv"                # 체결단가(원)
_OS_F_STATUS_CODE = "ord_stt"
_OS_F_STATUS_NAME = "ord_stt_nm"
_OS_F_REJECT = "rjct_rsn"


def _to_int(value) -> int:
    """'+59000', '59,000', '-1200' 등 키움 숫자 문자열을 int로."""
    s = str(value).strip().replace(",", "")
    if not s:
        return 0
    neg = s.startswith("-")
    s = s.lstrip("+-")
    digits = "".join(c for c in s if c.isdigit())
    n = int(digits) if digits else 0
    return -n if neg else n


class KiwoomClient:
    def __init__(self, settings: Settings, *, client: httpx.Client | None = None,
                 rate_limiter: RateLimiter | None = None):
        self.settings = settings
        self._http = client or httpx.Client(timeout=10.0)
        self._tokens = TokenManager(
            lambda: issue_token(self.settings, client=self._http))
        self._limiter = rate_limiter or RateLimiter()

    def _post(self, path: str, api_id: str, body: dict) -> dict:
        self._limiter.acquire(api_id)
        token = self._tokens.get()
        resp = self._http.post(
            f"{self.settings.rest_base_url}{path}",
            json=body,
            headers={
                "authorization": f"Bearer {token.value}",
                "api-id": api_id,
                "Content-Type": "application/json;charset=UTF-8",
            },
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("return_code", 0) != 0:
            raise KiwoomError(
                f"{api_id} 실패 (return_code={data.get('return_code')}): "
                f"{data.get('return_msg', '')}"
            )
        return data

    def current_price(self, stock_code: str) -> Quote:
        data = self._post("/api/dostk/stkinfo", "ka10001", {"stk_cd": stock_code})
        return Quote(
            stock_code=stock_code,
            price=abs(_to_int(data.get("cur_prc", 0))),      # 하락 부호 → 양수 크기
            name=str(data.get("stk_nm", "") or "").strip(),
            base_price=abs(_to_int(data.get("base_pric", 0))),
        )

    def balance(self) -> list[Holding]:
        data = self._post("/api/dostk/acnt", "kt00018",
                          {"qry_tp": "1", "dmst_stex_tp": "KRX"})
        rows = data.get("acnt_evlt_remn_indv_tot") or []
        return [
            Holding(stock_code=r["stk_cd"], qty=_to_int(r.get("rmnd_qty", 0)),
                    avg_price=_to_int(r.get("pur_pric", 0)))
            for r in rows
        ]

    def _order(self, api_id: str, stock_code: str, qty: int,
               price: int | None, order_type: OrderType) -> OrderResult:
        body = {
            "dmst_stex_tp": "KRX",
            "stk_cd": stock_code,
            "ord_qty": str(qty),
            "ord_uv": "" if (price is None or order_type == OrderType.MARKET) else str(price),
            "trde_tp": _TRDE_TP[order_type],
        }
        data = self._post("/api/dostk/ordr", api_id, body)
        return OrderResult(ord_no=str(data.get("ord_no", "")),
                           return_code=int(data.get("return_code", 0)),
                           return_msg=data.get("return_msg", ""))

    def place_buy(self, stock_code: str, qty: int, *, price: int | None = None,
                  order_type: OrderType = OrderType.MARKET) -> OrderResult:
        return self._order("kt10000", stock_code, qty, price, order_type)

    def place_sell(self, stock_code: str, qty: int, *, price: int | None = None,
                   order_type: OrderType = OrderType.MARKET) -> OrderResult:
        return self._order("kt10001", stock_code, qty, price, order_type)

    def cancel(self, stock_code: str, *, org_ord_no: str, qty: int,
               side: str = "BUY") -> OrderResult:
        # 키움 REST(kt10003)는 원주문번호로 방향을 안다(계약 통일용 인자).
        body = {"dmst_stex_tp": "KRX", "stk_cd": stock_code,
                "org_ord_no": org_ord_no, "cncl_qty": str(qty)}
        data = self._post("/api/dostk/ordr", "kt10003", body)
        return OrderResult(ord_no=str(data.get("ord_no", "")),
                           return_code=int(data.get("return_code", 0)),
                           return_msg=data.get("return_msg", ""))

    def order_status(self, *, start_date: str, end_date: str,
                     code: str | None = None,
                     fill_state: str = "0") -> list[OrderStatus]:
        """체결/미체결 조회 (best-effort). 응답 행을 OrderStatus 로 매핑.

        fill_price 는 원(정수, _to_int) — 키움은 통화 변환 없음(하나만 센트 변환).
        api-id·필드명은 모듈 상단 상수로 분리(장중 실측 확정 필요), 필드 접근은
        .get() 방어적. 트레이더는 start_date=end_date=<오늘>로 호출한다.
        """
        body = {
            "ord_dt": start_date,          # 조회일자 (실측 확정 필요)
            "qry_tp": fill_state,          # 0전체/1체결/2미체결 (실측 확정 필요)
            "stk_cd": code or "",
            # 거래소 구분 키는 이 클라이언트의 다른 계정/주문 TR(kt00018·kt1000x)과 동일하게
            # 'dmst_stex_tp' 로 통일한다(이전 'stex_tp' 는 어댑터 내부 불일치였음, 실측 확정 필요).
            "dmst_stex_tp": "KRX",
        }
        data = self._post(_ORDER_STATUS_PATH, _ORDER_STATUS_API_ID, body)
        rows = data.get(_OS_ROWS_KEY) or []
        out: list[OrderStatus] = []
        for r in rows:
            out.append(OrderStatus(
                ordr_dt=str(r.get(_OS_F_ORDR_DT, "") or ""),
                ord_no=str(r.get(_OS_F_ORD_NO, "") or ""),
                stock_code=str(r.get(_OS_F_STOCK, "") or ""),
                order_qty=_to_int(r.get(_OS_F_ORDER_QTY, 0)),
                filled_qty=_to_int(r.get(_OS_F_FILLED_QTY, 0)),
                fill_price=_to_int(r.get(_OS_F_FILL_PRICE, 0)),   # 원(센트변환 없음)
                remain_qty=_to_int(r.get(_OS_F_REMAIN_QTY, 0)),
                status_code=str(r.get(_OS_F_STATUS_CODE, "") or ""),
                status_name=str(r.get(_OS_F_STATUS_NAME, "") or ""),
                reject_reason=str(r.get(_OS_F_REJECT, "") or ""),
            ))
        return out

    def close(self) -> None:
        self._http.close()
