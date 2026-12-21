"""하나 1Q OpenAPI OCX 실제 구현 (RealOcx) — 32bit 전용. 실OCX라 테스트 불가.

설계 원칙(오주문 방지 최우선):
  * 각 TR 입력필드 조립은 **순수함수**(모듈 top-level)로 분리한다.
    build_order_input / build_cancel_input / build_confirm_input /
    build_balance_input / usd_str / resolve_sell_buy / order_mkt_cd /
    split_account 는 PyQt5/pythoncom 없이 64bit venv 에서 import·유닛테스트 가능.
  * PyQt5/pythoncom 은 32bit 인프로세스 전용 → 반드시 메서드 내부에서 지연 import.
  * dynamicCall 시그니처는 C:\\1Q OpenAPI\\Example\\python\\test.py(로그인/이벤트펌프/
    OTS4201Q22 잔고)·buy_samsung.py(주문 RequestTran 패턴)를 그대로 모방한다.
  * 값이 조금이라도 불확실하면 주문/취소 TR 을 **보내기 전에** 명확한 예외로 중단한다
    (blast-radius 0). 현재가도 심볼 불일치/양수 아님/타임아웃 시 예외(쓰레기 시세 금지).

권위 필드정의(출처: [별첨]해외주식서비스목록.xlsx, [별첨]FID통신전문가이드.xlsx,
test.py, sample_FidSingle.py, MFC ATSStockSiseDlg.cpp). 금액은 USD 소수 문자열.

  [주문   OTS4201U01] in=OTS4201U01_in  out=OTS4201U01_out          RequestTran "U"
  [취소   OTS4201U03] in=OTS4201U03_in  out=OTS4201U03_out          RequestTran "U"
  [체결확인 OTS4296Q23] in=OTS4296Q23_in out=OTS4296Q23_out_sub01(다중) "Q"
  [잔고   OTS4201Q22] in=OTS4201Q22_in  out=OTS4201Q22_out_sub01(다중) "Q"
  [현재가]           해외 현재가 전용 Tran 없음 → GID 1000(기본시세) 단건 FID 조회.
        입력 9002=종목코드·9001=시장분류코드·GID=1000, 출력 FID
        4=현재가(PRPR)·3=종목명(KOR_ISNM)·16=기준가(SDPR)·10=전일종가(PRDY_CLPR).
        RequestFid → OnGetFidData 안에서 GetFidOutputData 로 수신(동기, 폴링 적합).
        참고: '0310' 은 FID 가 아니라 HTS 화면번호(해외주식현재가)이다.
"""
from __future__ import annotations

import os
import sys
from decimal import Decimal, InvalidOperation
from typing import List, Optional, Tuple

from .notice import notice_text

# --- 에이전트 이벤트(OnAgentEventHandler) 코드 — sample_Acnt.py 주석 이식 ---
# 반행(콜백 정지) 원인 규명용 계측: 102/104/150 이 세션 킥의 스모킹건이다.
AGENT_EVENT_NAMES = {
    100: "연결 완료", 101: "소켓 연결 중", 102: "소켓 단절",
    103: "소켓 단절 중", 104: "재접속 요청", 105: "소켓 연결 실패",
    150: "다중접속 알림(다른 기기 로그인)", 151: "긴급공지", 160: "팝업 메시지",
}
AGENT_EVENT_CRITICAL = {102, 103, 104, 105, 150}   # 세션 위협 → [경고] 표시

# --- TR 코드 --------------------------------------------------------------
BALANCE_TR = "OTS4201Q22"   # 해외 잔고
ORDER_TR = "OTS4201U01"     # 해외 주문
CANCEL_TR = "OTS4201U03"    # 해외 취소/정정
CONFIRM_TR = "OTS4296Q23"   # 해외 체결확인/주문내역

# --- 해외 현재가 (GID 1000 기본시세 단건조회) ----------------------------
PRICE_GID = "1000"          # 기본시세 GID (단건 : RequestFid)
# 출력 FID: 1=종목코드(ISCD) 3=한글종목명(KOR_ISNM) 4=현재가(PRPR)
#           16=기준가(SDPR) 10=전일종가(PRDY_CLPR)  — [별첨]FID통신전문가이드 GID1000 시트
PRICE_OUT_FIDS = "1,3,4,16,10"
FID_ISCD, FID_NAME, FID_PRPR, FID_SDPR, FID_PRDY_CLPR = "1", "3", "4", "16", "10"
# 해외 현재가용 시장분류코드(FID 9001, '시세' 도메인). [별첨]FID통신전문가이드
# '입력조건 시장분류코드(FID 9001)' 시트 등재값: 나스닥=NS, 뉴욕=YS, 아멕스=AS, OTC=OS.
# get_price(market 미지정)는 이 순서로 조회해 응답 종목코드(FID1)가 요청 심볼과
# 일치하는 시장을 채택한다(폴링 시 심볼→성공시장 캐시로 1왕복).
# 주의1: 같은 시트 주석 "해외주식은 GID에 따라 시장분류코드 값이 다를 수 있음" → 실계좌 검증 필요.
# 주의2: 주문/잔고의 OSTK_MKT_CD(01/YS/NS…) 와는 네임스페이스가 다를 수 있음(시세≠주문 도메인).
US_SISE_MARKETS: Tuple[str, ...] = ("NS", "YS", "AS", "OS")

# --- SELL_BUY_DCD (직관 반대 주의: 1=매도, 2=매수) -----------------------
SELL_BUY_BUY = "2"
SELL_BUY_SELL = "1"

# --- 매수 시 시장코드 = 미국 통화코드 "01"(USD) --------------------------
BUY_MKT_CD = "01"

# --- RequestTran 위치인자(test.py 모방) ----------------------------------
# (arg3, arg4, arg5, arg6, tr_type, request_cnt) — reqID/trCode 뒤 6개.
# 조회(Q): OTS4201Q22 잔고와 동일. 주문(U): buy_samsung(OTS1111U20)과 동일.
REQ_ARGS_QUERY: Tuple = ("N", "1", "", "9999", "Q", 0)
REQ_ARGS_ORDER: Tuple = ("N", "0", "", "9999", "U", 0)


# =========================================================================
# 순수함수 (top-level, PyQt 무관 — 64bit venv 에서 import/유닛테스트 가능)
# =========================================================================
def _ocx_text(value) -> str:
    """OCX ANSI(CP949) 문자열이 PyQt dynamicCall 에서 latin-1 로 잘못 디코드돼
    올라오는 것을 복원한다(예: 'ÇÇ±×¸¶' -> '피그마'). ASCII/숫자는 그대로,
    이미 정상 유니코드(>U+00FF 포함)면 원본 유지."""
    s = str(value or "")
    try:
        return s.encode("latin-1").decode("cp949")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return s


def usd_str(price_usd) -> str:
    """USD 지정가를 지수표기 없는 소수 문자열로 변환.

    예: 63.74 -> "63.74", "63.740" -> "63.74", 100 -> "100", 0 -> "0".
    None/"" 은 "" 로. 파싱 불가/음수는 ValueError(오주문 방지).
    """
    if price_usd is None or price_usd == "":
        return ""
    try:
        d = Decimal(str(price_usd).strip().replace(",", ""))
    except (InvalidOperation, ValueError) as exc:  # noqa: PERF203
        raise ValueError(f"가격 파싱 실패: {price_usd!r}") from exc
    if d < 0:
        raise ValueError(f"가격은 음수일 수 없습니다: {price_usd!r}")
    # normalize 로 후행 0 제거하되, 정수의 지수표기(1E+2)는 fixed-point 로 전개.
    s = format(d.normalize(), "f")
    return s


def resolve_sell_buy(side) -> str:
    """side -> SELL_BUY_DCD. BUY->"2"(매수) / SELL->"1"(매도). 그 외 ValueError."""
    s = str(side).strip().upper()
    if s == "BUY":
        return SELL_BUY_BUY
    if s == "SELL":
        return SELL_BUY_SELL
    raise ValueError(f"알 수 없는 매매구분(side): {side!r} (BUY/SELL 만 허용)")


def order_mkt_cd(side, balance_mkt_cd) -> str:
    """주문 시장코드(OSTK_MKT_CD).

    BUY  -> "01"(미국 통화코드 USD).
    SELL -> 잔고조회(OTS4201Q22)가 돌려준 OSTK_MKT_CD 그대로(YS/NS/AS/OS 등).
            비어 있으면 매도 시장을 특정할 수 없으므로 ValueError(오주문 방지).
    """
    s = str(side).strip().upper()
    if s == "BUY":
        return BUY_MKT_CD
    if s == "SELL":
        code = str(balance_mkt_cd or "").strip()
        if not code:
            raise ValueError("매도 주문에 잔고 OSTK_MKT_CD 가 필요합니다(시장코드 미상).")
        return code
    raise ValueError(f"알 수 없는 매매구분(side): {side!r}")


def split_account(account) -> Tuple[str, str]:
    """원계좌 문자열 -> (main8, product). '12345678-01' -> ('12345678','01').

    대시가 없으면 앞 8자리를 main, 나머지를 product 로 본다.
    """
    s = str(account or "").strip()
    if "-" in s:
        main, product = s.split("-", 1)
        return main.strip(), product.strip()
    return s[:8], s[8:]


def _pos_qty(qty) -> str:
    q = int(qty)
    if q <= 0:
        raise ValueError(f"주문/취소 수량은 양수여야 합니다: {qty!r}")
    return str(q)


def build_order_input(*, ctno: str, apno: str, pwd_enc: str, symbol: str,
                      mkt_cd: str, sell_buy: str, qty, price_usd, prc_dcd: str = "1"
                      ) -> List[Tuple[str, str]]:
    """OTS4201U01_in 필드리스트(순서 유지).

    prc_dcd(주문가격구분): "1"=지정가, "2"=시장가. 시장가는 가격을 무시(0).
    오주문 방지: 심볼/시장코드/암호PWD 공백, 수량<=0 이면 예외. 지정가는 가격<=0 예외.
    """
    symbol = str(symbol or "").strip().upper()
    if not symbol:
        raise ValueError("주문 종목코드(OVRS_SMBL_CD)가 비어 있습니다.")
    if not str(mkt_cd or "").strip():
        raise ValueError("주문 시장코드(OSTK_MKT_CD)가 비어 있습니다.")
    if sell_buy not in (SELL_BUY_BUY, SELL_BUY_SELL):
        raise ValueError(f"SELL_BUY_DCD 값이 올바르지 않습니다: {sell_buy!r}")
    if not str(pwd_enc or ""):
        raise ValueError("암호화된 계좌비밀번호(PWD)가 비어 있습니다.")
    if prc_dcd not in ("1", "2"):
        raise ValueError(f"주문가격구분(prc_dcd)은 1(지정가)/2(시장가): {prc_dcd!r}")
    qty_s = _pos_qty(qty)
    if prc_dcd == "2":              # 시장가 — 가격 무시(0)
        price_s = "0"
    else:                          # 지정가 — 양수 필수
        price_s = usd_str(price_usd)
        if not price_s or Decimal(price_s) <= 0:
            raise ValueError(f"지정가 주문가는 양수여야 합니다: {price_usd!r}")
    return [
        ("CTNO", str(ctno)),
        ("APNO", str(apno)),
        ("PWD", str(pwd_enc)),
        ("OVRS_SMBL_CD", symbol),
        ("OSTK_MKT_CD", str(mkt_cd)),
        ("SELL_BUY_DCD", sell_buy),
        ("OSTK_ORDR_PRC_DCD", prc_dcd),   # 1=지정가, 2=시장가
        ("OSTK_ORDR_CND_DCD", "1"),
        ("ORDR_QNT", qty_s),
        ("OSTK_ORDR_PRC", price_s),
        ("WRAP_PLN_SN", "0"),
    ]


def build_cancel_input(*, ctno: str, apno: str, pwd_enc: str, ordr_dt: str,
                       ordr_sn: str, qty, price_usd="0"
                       ) -> List[Tuple[str, str]]:
    """OTS4201U03_in 필드리스트(전부취소). RVSE_CNCL_DCD="2"(취소).

    오주문 방지: ORDR_DT(8자리 YYYYMMDD)·ORDR_SN 필수, 수량<=0 예외.
    """
    ordr_dt = str(ordr_dt or "").strip()
    if len(ordr_dt) != 8 or not ordr_dt.isdigit():
        raise ValueError(f"ORDR_DT 는 8자리 YYYYMMDD 여야 합니다: {ordr_dt!r}")
    ordr_sn = str(ordr_sn or "").strip()
    if not ordr_sn:
        raise ValueError("취소 대상 ORDR_SN(원주문번호)이 비어 있습니다.")
    qty_s = _pos_qty(qty)
    return [
        ("CTNO", str(ctno)),
        ("APNO", str(apno)),
        ("PWD", str(pwd_enc)),
        ("ORDR_DT", ordr_dt),
        ("ORDR_SN", ordr_sn),
        ("RVSE_CNCL_DCD", "2"),           # 2=취소(1=정정)
        ("OSTK_ORDR_PRC_DCD", "1"),
        ("OSTK_RVSE_CNCL_QNT_DCD", "2"),  # 2=전부
        ("ORDR_QNT", qty_s),
        ("OSTK_ORDR_PRC", usd_str(price_usd)),
        ("OSTK_ORDR_CND_DCD", "1"),
        ("WRAP_PLN_SN", "0"),
    ]


def build_confirm_input(*, ctno: str, apno: str, pwd_enc: str,
                        start_date: str, end_date: str, symbol: str = "",
                        fill_state: str = "0") -> List[Tuple[str, str]]:
    """OTS4296Q23_in 필드리스트. CNCS_NCNC_DCD: 0전체/1체결/2미체결."""
    start_date = str(start_date or "").strip()
    end_date = str(end_date or "").strip()
    if len(start_date) != 8 or not start_date.isdigit():
        raise ValueError(f"INQ_STRT_DT 는 8자리 YYYYMMDD 여야 합니다: {start_date!r}")
    if len(end_date) != 8 or not end_date.isdigit():
        raise ValueError(f"INQ_END_DT 는 8자리 YYYYMMDD 여야 합니다: {end_date!r}")
    if fill_state not in ("0", "1", "2"):
        raise ValueError(f"CNCS_NCNC_DCD 는 0/1/2 여야 합니다: {fill_state!r}")
    return [
        ("CTNO", str(ctno)),
        ("APNO", str(apno)),
        ("PWD", str(pwd_enc)),
        ("INQ_STRT_DT", start_date),
        ("INQ_END_DT", end_date),
        ("OSTK_MKT_GRUP_CD", "00"),               # 00=전체
        ("OVRS_SMBL_CD", str(symbol or "").strip().upper()),
        ("SELL_BUY_DCD", "0"),                    # 0=전체
        ("CNCS_NCNC_DCD", fill_state),
        ("SORT_DCD", "1"),                        # 1=정순
        ("FTNG_DCD", "1"),                        # 1=건별
    ]


def build_balance_input(*, ctno: str, apno: str, pwd_enc: str
                        ) -> List[Tuple[str, str]]:
    """OTS4201Q22_in 필드리스트. FEE_DVSN="1"(수수료포함), BLN_DCD="%"(전체)."""
    return [
        ("CTNO", str(ctno)),
        ("APNO", str(apno)),
        ("PWD", str(pwd_enc)),
        ("FEE_DVSN", "1"),
        ("BLN_DCD", "%"),
    ]


def _to_float(value) -> float:
    """OCX 출력문자열(콤마/공백 포함 가능) -> float. 빈값 0.0."""
    s = str(value or "").strip().replace(",", "")
    if not s:
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def _to_int(value) -> int:
    """OCX 출력문자열 -> int(소수부 절사). 빈값 0."""
    return int(_to_float(value))


def _price_num(value) -> Optional[float]:
    """USD 시세 문자열 -> float. 빈값/파싱불가는 None(주의: 여기서 0 을 만들지 않음).

    Decimal 로 파싱해 이진 부동소수 오차를 피하고, 파싱 실패/공백이면 None 을
    돌려 상위(parse_price_fields)가 '유효한 시세 없음'으로 판단하도록 한다.
    """
    s = str(value or "").strip().replace(",", "")
    if not s:
        return None
    try:
        return float(Decimal(s))
    except (InvalidOperation, ValueError):
        return None


def build_price_input(*, symbol: str, market: str) -> List[Tuple[str, str]]:
    """GID 1000 해외 현재가 조회 입력 FID 리스트(순서 유지).

    9002=종목코드(INPUT_ISCD1), 9001=시장분류코드(INPUT_COND_MRKT_DIV_CODE),
    GID=1000(기본시세). 심볼/시장코드가 비면 조회 오염 방지 위해 예외.
    호출순서는 MFC ATSStockSiseDlg / sample_FidSingle 과 동일(9002→9001→GID).
    """
    sym = str(symbol or "").strip().upper()
    if not sym:
        raise ValueError("현재가 조회 종목코드(9002)가 비어 있습니다.")
    mkt = str(market or "").strip().upper()
    if not mkt:
        raise ValueError("현재가 조회 시장코드(9001)가 비어 있습니다.")
    return [("9002", sym), ("9001", mkt), ("GID", PRICE_GID)]


def parse_price_fields(raw: dict, *, symbol: str) -> dict:
    """GID 1000 응답(row0 FID dict) -> {price, name, base_price} (USD float).

    안전(오판 방지 최우선): 아래 중 하나라도 어긋나면 ValueError 로 중단하고
    **절대 0/쓰레기 시세를 반환하지 않는다**(잘못된 시세는 매매판단을 오염).
      * 응답 종목코드(FID1 ISCD)가 있는데 요청 심볼과 다르면 → 시장 오매칭.
      * 현재가(FID4 PRPR)가 양수로 파싱되지 않으면.
      * 기준가(FID16 SDPR)도 전일종가(FID10 PRDY_CLPR)도 양수가 아니면.
    종목명(FID3 KOR_ISNM)은 해외종목의 경우 비어있을 수 있어 심볼로 폴백.
    """
    sym = str(symbol or "").strip().upper()
    if not sym:
        raise ValueError("현재가 파싱: 요청 심볼이 비어 있습니다.")
    iscd = str(raw.get(FID_ISCD) or "").strip()
    if iscd and iscd.upper() != sym:
        raise ValueError(
            f"현재가 응답 종목코드 불일치: 요청 {sym!r} != 응답 {iscd!r} (시장 오매칭).")
    price = _price_num(raw.get(FID_PRPR))
    if price is None or price <= 0:
        raise ValueError(
            f"현재가(FID4 PRPR)가 유효한 양수가 아닙니다: {raw.get(FID_PRPR)!r}")
    base = _price_num(raw.get(FID_SDPR))
    if base is None or base <= 0:
        base = _price_num(raw.get(FID_PRDY_CLPR))
    if base is None or base <= 0:
        raise ValueError(
            f"기준가(FID16 SDPR)/전일종가(FID10 PRDY_CLPR)가 유효하지 않습니다: "
            f"SDPR={raw.get(FID_SDPR)!r} PRDY_CLPR={raw.get(FID_PRDY_CLPR)!r}")
    name = str(raw.get(FID_NAME) or "").strip()
    return {"price": price, "name": name or sym, "base_price": base}


# =========================================================================
# RealOcx — 32bit 실OCX 구현 (지연 import)
# =========================================================================
class RealOcx:
    """하나 OCX 실 구현. connect() 로 로그인 후 조회/주문/취소를 수행한다.

    반환 금액은 모두 USD 소수(사이드카/OCX 경계 규약). 센트 int 변환은
    my_magic 측 HanaClient 경계에서 수행한다.
    """

    def __init__(self, *, account: Optional[str] = None,
                 account_pw: Optional[str] = None,
                 user_id: Optional[str] = None,
                 login_pw: Optional[str] = None,
                 cert_pw: Optional[str] = None,
                 server_mode: int = 0,
                 notify=None):
        # 원계좌 "12345678-01" 및 계좌비밀번호(평문 — TR 전송 시 GetEncrpyt 암호화).
        self.account = account or os.environ.get("HANA_ACCOUNT", "")
        # 계좌비밀번호 미설정 시 로그인 비밀번호를 재사용(하나 관례상 동일한 경우 다수).
        self.account_pw = (account_pw
                           or os.environ.get("HANA_ACCOUNT_PW")
                           or os.environ.get("HANA_PASSWORD", ""))
        # 로그인 자격(ID/PW/공인인증서 암호).
        self.user_id = user_id or os.environ.get("HANA_USER_ID") \
            or os.environ.get("HANA_ID", "")
        self.login_pw = login_pw or os.environ.get("HANA_PASSWORD", "")
        self.cert_pw = cert_pw or os.environ.get("HANA_CERT_PASSWORD") \
            or os.environ.get("CERT_PASSWORD", "")
        self.server_mode = int(server_mode)  # 0=실서버, 1=모의
        # (msg)->None. 긴급공지 등을 텔레그램으로 넘긴다(notice.py). None 이면 로그만.
        self.notify = notify

        self._app = None              # QApplication
        self._ocx = None              # QAxWidget(HFCommAgentCtrl)
        self._ctno: str = ""          # 대체계좌(영숫자9) — GetAccInfo 로 해결
        self._apno: str = ""          # 상품번호(예 "01")
        self._pwd_enc: str = ""       # GetEncrpyt(account_pw)
        self.logged_in: bool = False

        # 이벤트펌프 동기화(OnGetTranData 콜백이 갱신).
        self._current_req_id: int = -1
        self._current_tr_code: str = ""
        self._tr_received: bool = False
        self._tr_error: bool = False
        # Tran 출력은 OnGetTranData 콜백 안에서만 유효(FID 와 동일). 요청 시 등록한
        # (out_rec, out_fields)를 콜백이 self._tran_rows 로 스냅샷한다.
        self._pending_out_rec: str = ""
        self._pending_out_fields: Tuple[str, ...] = ()
        self._pending_min_rows: int = 0
        self._tran_rows: List[dict] = []
        # 서버 응답 메시지(거부 사유 포함). 주문 TR out 레코드엔 ORDR_SN 뿐이라
        # 거부 사유는 GetCommRecvOptionValue(3=코드,4=메시지)로만 온다 → 콜백에서 캡처.
        self._tran_msg_code: str = ""
        self._tran_msg: str = ""

        # FID 조회(현재가) 동기화. GetFidOutputData 는 OnGetFidData 콜백 내부에서만
        # 유효하므로(guide.md), 콜백이 row0 값을 self._fid_row0 로 캡처한다.
        self._fid_req_id: int = -1
        self._fid_out_fids: Tuple[str, ...] = ()
        self._fid_row0: dict = {}
        self._fid_received: bool = False
        # 심볼->확정 시장코드 캐시(폴링 시 매번 후보 캐스케이드 반복 방지).
        self._mkt_cache: dict = {}
        # 에이전트 이벤트 이력(반행 사후 진단용). 콜백이 stderr 로그와 함께 적재.
        from collections import deque as _deque
        self.agent_events: "_deque" = _deque(maxlen=50)
        # TR 레이트리밋: 하나 API 는 "1초에 5건 초과 전송 불가". 시작 시 prime(FID)+
        # 계좌요약(잔고+예수금 TR)+reconcile 이 몰리면 초과 → 전송실패. 슬라이딩
        # 윈도로 최근 1초 요청수를 제한해(안전하게 4건/초) 초과 자체를 막는다.
        from collections import deque
        self._req_times: deque = deque()

    _RATE_LIMIT = 4        # 초당 최대 요청(하나 5건/초 제한에 여유 1건)
    _RATE_WINDOW = 1.0     # 초

    def _rate_gate(self) -> None:
        """최근 1초 요청이 한도면 가장 오래된 요청이 창을 벗어날 때까지 대기.

        RequestTran/RequestFid 공통 게이트(하나 서버는 총 요청수로 제한).
        """
        import time
        now = time.monotonic()
        q = self._req_times
        while q and now - q[0] > self._RATE_WINDOW:
            q.popleft()
        if len(q) >= self._RATE_LIMIT:
            time.sleep(self._RATE_WINDOW - (now - q[0]) + 0.02)
            now = time.monotonic()
            while q and now - q[0] > self._RATE_WINDOW:
                q.popleft()
        q.append(time.monotonic())

    # --- OCX 수명주기 ---------------------------------------------------
    def connect(self) -> "RealOcx":
        """QApplication/이벤트펌프 위에서 OCX 초기화·로그인·계좌해결. 32bit 전용."""
        import sys

        # pythoncom(pywin32)은 필수가 아니다 — QAxWidget 이 COM 을 초기화한다
        # (공식 test.py 도 pythoncom 미사용). 설치돼 있으면 COM 초기화 보강용으로
        # 쓰고, 없으면 건너뛴다(magic32 에 pywin32 미설치여도 동작).
        try:
            import pythoncom  # noqa: F401
        except ImportError:
            pass
        from PyQt5.QAxContainer import QAxWidget
        from PyQt5.QtWidgets import QApplication

        if not self.user_id or not self.login_pw:
            raise RuntimeError(
                "하나 로그인 자격 누락: HANA_USER_ID(HANA_ID)/HANA_PASSWORD 확인.")
        if not self.account:
            raise RuntimeError("HANA_ACCOUNT(원계좌 12345678-01) 미설정.")

        self._app = QApplication.instance() or QApplication(sys.argv)
        ocx = QAxWidget("HFCOMMAGENT.HFCommAgentCtrl.1")
        ocx.OnGetTranData.connect(self._on_get_tran_data)
        # FID/실시간은 현재가 경로(미확정)에서만 필요 — 콜백만 배선.
        try:
            ocx.OnGetFidData.connect(self._on_get_fid_data)
            ocx.OnGetRealData.connect(self._on_get_real_data)
        except Exception:  # noqa: BLE001 (일부 버전 시그니처 차이 허용)
            pass
        try:
            # 세션 이벤트(단절/재접속/다중접속 킥) 계측 — 반행 원인 규명(2026-07-27).
            ocx.OnAgentEventHandler.connect(self._on_agent_event)
        except Exception:  # noqa: BLE001
            pass
        self._ocx = ocx

        ocx.dynamicCall("SetOffAgentMessageBox(int)", 1)
        # ★ 해외주식 사용 설정(필수). 미호출 시 해외 시세/주문 요청이
        #   "해외주식 사용을 설정하지 않았습니다" 로 거부된다(문서 주의사항 #2,
        #   MFC OVStockOrdNewDlg OnInitDialog). v3.0+ 는 nOption=0 권장.
        ocx.dynamicCall("SetOptionalInitBox(int)", 0)
        ocx.dynamicCall("CommInit()")
        if int(ocx.dynamicCall("CommGetConnectState()") or 0) != 1:
            raise RuntimeError("OCX 통신 초기화 실패(CommGetConnectState != 1).")
        self._load_tran_resources()

        # 로그인(0=실서버/1=모의). test.py: SetLoginMode(0, mode) -> CommLogin.
        ocx.dynamicCall("SetLoginMode(int, int)", 0, self.server_mode)
        ret = ocx.dynamicCall(
            "CommLogin(QString, QString, QString)",
            self.user_id, self.login_pw, self.cert_pw)
        if int(ret or 0) != 1:
            raise RuntimeError(f"CommLogin 실패(ret={ret}).")

        self._resolve_account()
        self._pwd_enc = self._encrypt_pwd(self.account_pw)
        if not self._pwd_enc:
            raise RuntimeError("계좌비밀번호 암호화(GetEncrpyt) 실패.")
        self.logged_in = True
        return self

    def _load_tran_resources(self) -> None:
        """TranRes/*.res 리소스 로드(test.py 이식). TR 파싱에 필수."""
        ocx = self._ocx
        module_path = ocx.dynamicCall("GetApiAgentModulePath()")
        if not module_path:
            return
        res_dir = os.path.join(str(module_path), "TranRes")
        if not os.path.isdir(res_dir):
            return
        for name in os.listdir(res_dir):
            if name.lower().endswith(".res"):
                ocx.dynamicCall(
                    "LoadTranResource(QString)", os.path.join(res_dir, name))

    def _resolve_account(self) -> None:
        """원계좌 -> CTNO(대체계좌 영숫자9)/APNO(상품번호). GetAccInfo(0, main+product)."""
        main, product = split_account(self.account)
        if not (len(main) == 8 and main.isdigit()) or not product:
            raise RuntimeError(f"원계좌 형식 오류: {self.account!r} (예 12345678-01)")
        alt = self._ocx.dynamicCall("GetAccInfo(int, QString)", 0, main + product)
        alt = str(alt or "").strip()
        if len(alt) != 9:
            raise RuntimeError(
                f"대체계좌(CTNO) 조회 실패: GetAccInfo 반환={alt!r} (영숫자9 기대).")
        self._ctno = alt
        self._apno = product

    def _encrypt_pwd(self, pw: str) -> str:
        """평문 계좌비밀번호 -> GetEncrpyt 암호화(평문 전송 금지)."""
        if not pw:
            return ""
        enc = self._ocx.dynamicCall("GetEncrpyt(QString)", pw)
        return str(enc or "").strip()

    def _require_ready(self) -> None:
        if self._ocx is None or not self.logged_in:
            raise RuntimeError("RealOcx.connect() 를 먼저 호출하세요(OCX 미로그인).")

    # --- 이벤트 콜백/펌프 -----------------------------------------------
    def _on_get_tran_data(self, req_id, p_block, block_len) -> None:  # noqa: ANN001
        """Tran 응답. GetTranOutputData 는 이 콜백 안에서만 유효(하나 규약,
        test.py 도 콜백 내 파싱). 요청 시 등록한 레코드/필드를 즉시 스냅샷."""
        if int(req_id) != int(self._current_req_id):
            return
        # 서버 응답 메시지 캡처(거부 사유 통로). 주문 TR out 엔 ORDR_SN 뿐이라
        # 거부 시 이 옵션값(4=메시지)만이 사유("예수금이 부족합니다" 등)를 전한다.
        self._tran_msg_code = self._recv_opt(3)
        self._tran_msg = self._recv_opt(4)
        if self._pending_out_rec:
            ocx = self._ocx
            tr = self._current_tr_code
            rec = self._pending_out_rec
            try:
                cnt = int(ocx.dynamicCall(
                    "GetTranOutputRowCnt(QString, QString)", tr, rec) or 0)
            except Exception:  # noqa: BLE001
                cnt = 0
            # 단일레코드(ARRAY=0/1행) TR 은 GetTranOutputRowCnt 가 0을 주기도 해서,
            # min_rows 로 최소 행수를 강제해 row0 를 읽는다(예수금 OTS4201Q21 등).
            rows: List[dict] = []
            for r in range(max(cnt, self._pending_min_rows)):
                rows.append({f: _ocx_text(ocx.dynamicCall(
                    "GetTranOutputData(QString, QString, QString, int)",
                    tr, rec, f, r)) for f in self._pending_out_fields})
            self._tran_rows = rows
        self._tr_received = True

    def _on_get_fid_data(self, req_id, p_block, block_len) -> None:  # noqa: ANN001
        """FID 조회응답. GetFidOutputData 는 반드시 이 콜백 안에서 읽어야 유효.

        요청한 reqid 와 일치할 때만 row0 의 요청 FID 들을 self._fid_row0 로 캡처.
        """
        if int(req_id) != int(self._fid_req_id):
            return
        ocx = self._ocx
        try:
            cnt = int(ocx.dynamicCall("GetFidOutputRowCnt(int)", int(req_id)) or 0)
        except Exception:  # noqa: BLE001
            cnt = 0
        row0: dict = {}
        if cnt > 0:
            for fid in self._fid_out_fids:
                row0[fid] = _ocx_text(ocx.dynamicCall(
                    "GetFidOutputData(int, QString, int)",
                    int(req_id), fid, 0))
        self._fid_row0 = row0
        self._fid_received = True

    def _on_get_real_data(self, *args) -> None:  # noqa: ANN002
        pass

    def _on_agent_event(self, event_type, param=0, str_param="") -> None:  # noqa: ANN001
        """에이전트 이벤트(OnAgentEventHandler) 캡처 — 반행 원인 규명용 계측.

        102 소켓단절/104 재접속요청/150 다중접속(킥) 등 세션 이벤트가 콜백 정지의
        스모킹건인데 지금까지 미배선이라 증거가 없었다. stderr 로 남기고(콘솔 로그
        파일로 영속화) 이력에 적재한다. 이벤트 펌프 보호를 위해 절대 예외 금지."""
        try:
            try:
                code = int(event_type)
            except (TypeError, ValueError):
                code = -1
            name = AGENT_EVENT_NAMES.get(code, "알 수 없는 이벤트")
            text = _ocx_text(str_param).strip() if str_param else ""
            mark = "[경고] " if code in AGENT_EVENT_CRITICAL else ""
            from datetime import datetime as _dt
            stamp = _dt.now().strftime("%Y-%m-%d %H:%M:%S")
            self.agent_events.append((stamp, code, name, text))
            line = f"[sidecar_hana] {mark}AgentEvent {code} {name}"
            if text:
                line += f": {text}"
            print(f"{stamp} {line}", file=sys.stderr, flush=True)
            msg = notice_text(code, name, text)
            if msg and self.notify is not None:
                self.notify(msg)
        except Exception:  # noqa: BLE001 — 계측 실패가 본 기능을 해치면 안 됨
            pass

    def _wait_tran(self, timeout: float = 30.0) -> bool:
        """PyQt 이벤트 루프를 돌리며 OnGetTranData 를 대기(test.py 방식)."""
        import time

        start = time.time()
        while time.time() - start < timeout:
            self._app.processEvents()
            if self._tr_received or self._tr_error:
                break
            time.sleep(0.02)
        return self._tr_received and not self._tr_error

    def _last_err(self) -> str:
        try:
            return str(self._ocx.dynamicCall("GetLastErrMsg()") or "")
        except Exception:  # noqa: BLE001
            return ""

    def _recv_opt(self, opt: int) -> str:
        """수신응답 옵션값(GetCommRecvOptionValue): 3=메시지코드, 4=메시지,
        5=부가메시지코드, 6=부가메시지(하나 샘플 sample_FidArray.py). 실패는 ''."""
        try:
            return _ocx_text(
                self._ocx.dynamicCall("GetCommRecvOptionValue(int)", int(opt)))
        except Exception:  # noqa: BLE001
            return ""

    # --- 저수준 TR 실행 (dynamicCall 시그니처는 test.py 모방) ------------
    def _request(self, tr_code: str, in_rec: str,
                 fields: List[Tuple[str, str]], req_args: Tuple,
                 out_rec: str = "", out_fields: Tuple[str, ...] = (),
                 min_rows: int = 0) -> None:
        """CreateRequestID -> SetTranInputData 루프 -> RequestTran -> 콜백 대기.

        SetTranInputData(int, QString, QString, QString, QString)
            = (reqID, trCode, inRec, field, value)
        RequestTran(int, QString, QString, QString, QString, QString, QString, int)
            = (reqID, trCode, *req_args)  # req_args=(a3,a4,a5,a6,trType,cnt)
        """
        ocx = self._ocx
        self._rate_gate()   # 하나 5건/초 제한 준수(초과 전송 실패 방지)
        req_id = ocx.dynamicCall("CreateRequestID()")
        if req_id is None or int(req_id) < 0:
            raise RuntimeError(
                f"CreateRequestID 실패({tr_code}): {self._last_err()}")
        for field, value in fields:
            ocx.dynamicCall(
                "SetTranInputData(int, QString, QString, QString, QString)",
                int(req_id), tr_code, in_rec, field, str(value))

        self._current_req_id = int(req_id)
        self._current_tr_code = tr_code
        self._tr_received = False
        self._tr_error = False
        self._pending_out_rec = out_rec
        self._pending_out_fields = tuple(out_fields)
        self._pending_min_rows = int(min_rows)
        self._tran_rows = []
        self._tran_msg_code = ""
        self._tran_msg = ""

        a3, a4, a5, a6, tr_type, cnt = req_args
        result = ocx.dynamicCall(
            "RequestTran(int, QString, QString, QString, QString, QString, "
            "QString, int)",
            int(req_id), tr_code, a3, a4, a5, a6, tr_type, int(cnt))
        if result is None or int(result) < 0:
            raise RuntimeError(
                f"RequestTran({tr_code}) 전송 실패: {self._last_err()}")
        ok = self._wait_tran()
        self._pending_out_rec = ""  # 스냅샷 완료 — 등록 해제
        if not ok:
            raise TimeoutError(
                f"{tr_code} 응답 타임아웃/오류: {self._last_err()}")

    def _out(self, tr_code: str, out_rec: str, field: str, row: int) -> str:
        """콜백이 스냅샷한 Tran 출력행에서 값 반환(CP949 복원은 스냅샷 시 적용)."""
        if 0 <= int(row) < len(self._tran_rows):
            return self._tran_rows[int(row)].get(field, "")
        return ""

    def _row_count(self, tr_code: str, out_rec: str) -> int:
        """스냅샷된 Tran 출력행 수."""
        return len(self._tran_rows)

    # --- 조회 -----------------------------------------------------------
    def get_price(self, code: str, market: Optional[str] = None,
                  timeout: float = 5.0) -> dict:
        """해외 현재가(GID 1000 기본시세 단건조회). 반환 USD: {price, name, base_price}.

        경로(확정): CreateRequestID → SetFidInputData(9002,9001,GID=1000) →
        RequestFid("1,3,4,16,10","9999") → OnGetFidData 안에서 GetFidOutputData.
        (근거: [별첨]해외주식서비스목록.xlsx R8 '해외 시세=GID 1000 단건',
         [별첨]FID통신전문가이드 GID1000 시트, sample_FidSingle.py, ATSStockSiseDlg.cpp)

        market: FID9001 시장분류코드. 미지정(None)이면 미국 후보(NS/AS/OS)를 순차
            조회하며 **응답 종목코드(FID1)가 요청 심볼과 일치하는 시장만** 채택한다.
            NYSE 등 미등재 시장은 후보에 없으므로 필요 시 market 을 명시해야 한다.
        오판 방지: 심볼 불일치/현재가 비양수/타임아웃이면 예외(0/쓰레기 시세 미반환).
        """
        self._require_ready()
        symbol = str(code or "").strip().upper()
        if not symbol:
            raise ValueError("현재가 조회 종목코드가 비어 있습니다.")

        if market:
            raw = self._query_price_once(symbol, str(market), timeout)
            return parse_price_fields(raw, symbol=symbol)  # 실패 시 예외 전파

        # 시장 미지정: 캐시된 시장을 먼저, 그 다음 확정 후보를 순차 검증.
        cached = self._mkt_cache.get(symbol)
        order = ([cached] if cached else []) + \
            [m for m in US_SISE_MARKETS if m != cached]
        errors: List[str] = []
        for mkt in order:
            try:
                raw = self._query_price_once(symbol, mkt, timeout)
                result = parse_price_fields(raw, symbol=symbol)
                self._mkt_cache[symbol] = mkt   # 성공 시장 캐시(다음 폴링 1왕복)
                return result
            except (ValueError, TimeoutError, RuntimeError) as exc:
                if cached == mkt:
                    self._mkt_cache.pop(symbol, None)  # 캐시 무효화 후 재탐색
                errors.append(f"{mkt}:{exc}")
                continue
        raise RuntimeError(
            f"해외 현재가 조회 실패({symbol}): 후보시장 {US_SISE_MARKETS} 모두 무효 "
            f"(NYSE 등 미등재 시장이면 market 인자 필요). 상세: {' | '.join(errors)}")

    def _query_price_once(self, symbol: str, market: str,
                          timeout: float) -> dict:
        """GID 1000 단건 FID 조회 1회 왕복 → row0 FID dict 반환. 응답 없으면 예외."""
        import time

        ocx = self._ocx
        fields = build_price_input(symbol=symbol, market=market)
        self._rate_gate()   # 하나 5건/초 제한 준수(FID 조회도 포함)
        req_id = ocx.dynamicCall("CreateRequestID()")
        if req_id is None or int(req_id) < 0:
            raise RuntimeError(f"CreateRequestID 실패(price): {self._last_err()}")
        req_id = int(req_id)
        for fid, value in fields:
            ocx.dynamicCall(
                "SetFidInputData(int, QString, QString)", req_id, fid, value)

        self._fid_req_id = req_id
        self._fid_out_fids = tuple(PRICE_OUT_FIDS.split(","))
        self._fid_row0 = {}
        self._fid_received = False
        try:
            ret = ocx.dynamicCall(
                "RequestFid(int, QString, QString)",
                req_id, PRICE_OUT_FIDS, "9999")
            if ret is None or int(ret) < 0:
                raise RuntimeError(
                    f"RequestFid(price {symbol}@{market}) 전송 실패: "
                    f"{self._last_err()}")
            start = time.time()
            while time.time() - start < timeout:
                self._app.processEvents()
                if self._fid_received:
                    break
                time.sleep(0.02)
            if not self._fid_received:
                raise TimeoutError(
                    f"OnGetFidData 응답 타임아웃(price {symbol}@{market}): "
                    f"{self._last_err()}")
            return dict(self._fid_row0)
        finally:
            self._fid_req_id = -1
            try:
                ocx.dynamicCall("ReleaseRqId(int)", req_id)
            except Exception:  # noqa: BLE001
                pass

    def get_balance(self) -> List[dict]:
        """해외 잔고(OTS4201Q22). 반환 USD: [{stock_code, qty, avg_price}]."""
        rows = self._balance_rows()
        return [
            {"stock_code": r["stock_code"], "qty": r["qty"],
             "avg_price": r["avg_price"]}
            for r in rows
        ]

    def _balance_rows(self) -> List[dict]:
        """잔고 원행(매도 시장코드 OSTK_MKT_CD 포함). 내부용."""
        self._require_ready()
        fields = build_balance_input(
            ctno=self._ctno, apno=self._apno, pwd_enc=self._pwd_enc)
        out_rec = f"{BALANCE_TR}_out_sub01"
        self._request(BALANCE_TR, f"{BALANCE_TR}_in", fields, REQ_ARGS_QUERY,
                      out_rec=out_rec,
                      out_fields=("OVRS_SMBL_CD", "OSTK_MKT_CD", "PRDT_NM",
                                  "CNB_BLN_QNT", "SELL_PSBL_QNT",
                                  "OSTK_BUY_PRC", "OSTK_CLPR",
                                  "OSTK_BUY_AMT", "OSTK_FRCR_EVL_AMT"))
        rows: List[dict] = []
        for r in range(self._row_count(BALANCE_TR, out_rec)):
            rows.append({
                "stock_code": self._out(BALANCE_TR, out_rec, "OVRS_SMBL_CD", r).strip(),
                "mkt_cd": self._out(BALANCE_TR, out_rec, "OSTK_MKT_CD", r).strip(),
                "name": self._out(BALANCE_TR, out_rec, "PRDT_NM", r).strip(),
                "qty": _to_int(self._out(BALANCE_TR, out_rec, "CNB_BLN_QNT", r)),
                "sell_avail": _to_int(
                    self._out(BALANCE_TR, out_rec, "SELL_PSBL_QNT", r)),
                "avg_price": _to_float(
                    self._out(BALANCE_TR, out_rec, "OSTK_BUY_PRC", r)),
                "cur_price": _to_float(
                    self._out(BALANCE_TR, out_rec, "OSTK_CLPR", r)),
                # 계좌 요약(USD)용: 종목별 매수금액·외화평가금액
                "buy_amt": _to_float(
                    self._out(BALANCE_TR, out_rec, "OSTK_BUY_AMT", r)),
                "frcr_eval": _to_float(
                    self._out(BALANCE_TR, out_rec, "OSTK_FRCR_EVL_AMT", r)),
            })
        return rows

    # 외화잔고(예수금) TR — 공식 MFC 샘플(OVStockOrdNewDlg) 파라미터 준수:
    #   PreNext="0"(일반조회), req_cnt=0, 입력 CTNO/APNO/PWD. USD 통화행 채택.
    _FBAL_TR = "OTS4201Q21"
    _FBAL_ARGS: Tuple = ("N", "0", "", "9999", "Q", 0)

    def _foreign_deposit_usd(self) -> dict:
        """외화잔고(OTS4201Q21)의 USD 행 → 예수금/D+2/주문가능(USD). 없으면 {}.

        FRCR_BLN_AMT(외화잔고금액)=예수금, FRCR_PRSM_DACA(외화추정예수금)=D+2,
        OSTK_ORDR_PSBL_AMT(주문가능금액)=매수가능현금.
        """
        rec = f"{self._FBAL_TR}_out_sub01"
        self._request(self._FBAL_TR, f"{self._FBAL_TR}_in",
                      [("CTNO", self._ctno), ("APNO", self._apno),
                       ("PWD", self._pwd_enc)],
                      self._FBAL_ARGS, out_rec=rec,
                      out_fields=("CRRY_CD", "FRCR_BLN_AMT", "FRCR_PRSM_DACA",
                                  "OSTK_ORDR_PSBL_AMT"),
                      min_rows=1)
        for r in range(self._row_count(self._FBAL_TR, rec)):
            if self._out(self._FBAL_TR, rec, "CRRY_CD", r).strip().upper() == "USD":
                return {
                    "deposit": _to_float(
                        self._out(self._FBAL_TR, rec, "FRCR_BLN_AMT", r)),
                    "deposit_d2": _to_float(
                        self._out(self._FBAL_TR, rec, "FRCR_PRSM_DACA", r)),
                    "orderable": _to_float(
                        self._out(self._FBAL_TR, rec, "OSTK_ORDR_PSBL_AMT", r)),
                }
        return {}

    def get_account(self) -> dict:
        """계좌 요약(USD). 잔고(OTS4201Q22) 종목별 매수/외화평가금액을 합산해
        총매입·총평가·평가손익·수익률을 계산하고, 외화잔고(OTS4201Q21)에서
        USD 예수금/D+2/주문가능금액을 조회해 추정자산(예수금+총평가)까지 채운다.
        """
        rows = self._balance_rows()
        total_buy = sum(r.get("buy_amt", 0.0) for r in rows)
        total_eval = sum(r.get("frcr_eval", 0.0) for r in rows)
        total_pnl = total_eval - total_buy
        pct = round(total_pnl / total_buy * 100, 2) if total_buy else 0.0
        out = {
            "total_buy": total_buy,
            "total_eval": total_eval,
            "total_pnl": total_pnl,
            "pnl_pct": pct,
        }
        try:
            dep = self._foreign_deposit_usd()   # USD 예수금(미제공 시 {})
        except Exception:  # noqa: BLE001 - 예수금 실패해도 평가요약은 유지
            dep = {}
        if dep:
            out.update(dep)
            out["est_asset"] = dep["deposit"] + total_eval   # 추정자산=예수금+평가
        return out

    def get_order_status(self, *, start_date: str, end_date: str,
                         code: Optional[str] = None,
                         fill_state: str = "0") -> List[dict]:
        """해외 체결확인/주문내역(OTS4296Q23). 반환 USD 소수, 다중행.

        fill_state -> CNCS_NCNC_DCD: '0'전체/'1'체결/'2'미체결.
        취소 경로(_resolve_ordr_dt)와 /order_status 라우트가 공유하는 단일 파서.
        """
        self._require_ready()
        fields = build_confirm_input(
            ctno=self._ctno, apno=self._apno, pwd_enc=self._pwd_enc,
            start_date=start_date, end_date=end_date,
            symbol=code or "", fill_state=fill_state)
        out_rec = f"{CONFIRM_TR}_out_sub01"
        self._request(CONFIRM_TR, f"{CONFIRM_TR}_in", fields, REQ_ARGS_QUERY,
                      out_rec=out_rec,
                      out_fields=("ORDR_DT", "ORDR_SN", "OVRS_SMBL_CD", "ORDR_QNT",
                                  "CNCS_QNT", "OSTK_CNCS_PRC", "ORDR_RMN_QNT",
                                  "OSTK_ORDR_STTS_DCD", "OSTK_ORDR_STTS_NM",
                                  "OSTK_ORDR_RJCT_RSN_CTNS"))
        # 참고: RequestTran req_cnt="9999" 로 한 번에 최대 9999행 수신.
        #   연속조회(PreNext)가 필요할 만큼의 일중 주문건은 실무상 드물다.
        #   TODO(pre_next): 9999 초과 대량 이력이 필요하면 연속조회 인자 확정.
        rows: List[dict] = []
        for r in range(self._row_count(CONFIRM_TR, out_rec)):
            rows.append({
                "ordr_dt": self._out(CONFIRM_TR, out_rec, "ORDR_DT", r).strip(),
                "ord_no": self._out(CONFIRM_TR, out_rec, "ORDR_SN", r).strip(),
                "stock_code": self._out(
                    CONFIRM_TR, out_rec, "OVRS_SMBL_CD", r).strip(),
                "order_qty": _to_int(self._out(CONFIRM_TR, out_rec, "ORDR_QNT", r)),
                "filled_qty": _to_int(self._out(CONFIRM_TR, out_rec, "CNCS_QNT", r)),
                "fill_price": _to_float(
                    self._out(CONFIRM_TR, out_rec, "OSTK_CNCS_PRC", r)),
                "remain_qty": _to_int(
                    self._out(CONFIRM_TR, out_rec, "ORDR_RMN_QNT", r)),
                "status_code": self._out(
                    CONFIRM_TR, out_rec, "OSTK_ORDR_STTS_DCD", r).strip(),
                "status_name": self._out(
                    CONFIRM_TR, out_rec, "OSTK_ORDR_STTS_NM", r).strip(),
                "reject_reason": self._out(
                    CONFIRM_TR, out_rec, "OSTK_ORDR_RJCT_RSN_CTNS", r).strip(),
            })
        return rows

    # --- 주문/취소 ------------------------------------------------------
    def place_order(self, code: str, side: str, qty: int,
                    price: Optional[float], order_type: str) -> dict:
        """해외 주문(OTS4201U01). price 는 USD. 지정가(LIMIT)/시장가(MARKET) 지원.

        시장가(OSTK_ORDR_PRC_DCD=2)는 하나 API 스펙상 지원. 단 미국 연장시간
        (프리/애프터)엔 거부될 수 있어, 시장가 사용은 정규장 판단을 상위(트레이더)에서
        한다. 여기선 order_type 대로 전송.
        오주문 방지: side 는 BUY/SELL 만. 지정가는 price 양수 필수(build_order_input).
        매도 시장코드는 잔고(OTS4201Q22)에서 실조회한 OSTK_MKT_CD 를 사용.
        """
        self._require_ready()
        sell_buy = resolve_sell_buy(side)  # BUY/SELL 외 즉시 예외
        ot = str(order_type or "").strip().upper()
        prc_dcd = "2" if ot == "MARKET" else "1"   # 2=시장가, 1=지정가
        if prc_dcd == "1" and price is None:
            raise ValueError("지정가 주문은 price(USD)가 필요합니다.")

        symbol = str(code).strip().upper()
        if str(side).strip().upper() == "SELL":
            mkt_cd = self._lookup_sell_mkt_cd(symbol)
        else:
            mkt_cd = order_mkt_cd("BUY", None)  # "01"

        fields = build_order_input(
            ctno=self._ctno, apno=self._apno, pwd_enc=self._pwd_enc,
            symbol=symbol, mkt_cd=mkt_cd, sell_buy=sell_buy,
            qty=qty, price_usd=(price or 0), prc_dcd=prc_dcd)
        self._request(ORDER_TR, f"{ORDER_TR}_in", fields, REQ_ARGS_ORDER,
                      out_rec=f"{ORDER_TR}_out", out_fields=("ORDR_SN",))
        ord_no = self._out(ORDER_TR, f"{ORDER_TR}_out", "ORDR_SN", 0).strip()
        if not ord_no:
            reason = (self._tran_msg or self._last_err()).strip()
            msg = f"주문 거부: {reason}" if reason \
                else "주문 응답에 ORDR_SN 없음(사유 미상)"
            return {"ord_no": "", "return_code": -1, "return_msg": msg}
        return {"ord_no": ord_no, "return_code": 0, "return_msg": "OK"}

    def _lookup_sell_mkt_cd(self, symbol: str) -> str:
        """매도 시장코드: 잔고에서 symbol 행의 OSTK_MKT_CD. 미보유면 예외(오주문 방지)."""
        for row in self._balance_rows():
            if row.get("stock_code", "").upper() == symbol:
                return order_mkt_cd("SELL", row.get("mkt_cd"))
        raise ValueError(
            f"매도 시장코드 확인 실패: 잔고에 {symbol!r} 없음(미보유 매도 차단).")

    def _today_us(self) -> str:
        """미국 동부 기준 오늘 YYYYMMDD(취소 대상 당일주문 조회창)."""
        from datetime import datetime, timedelta, timezone

        # 미 동부는 UTC-5(EST)/-4(EDT). 보수적으로 UTC-4 로 당일 경계를 잡으면
        # 개장(뉴욕 09:30 = UTC 13:30/14:30)엔 안전하며, 취소는 당일 미체결 대상.
        et = datetime.now(timezone.utc) - timedelta(hours=4)
        return et.strftime("%Y%m%d")

    def _resolve_ordr_dt(self, org_ord_no: str) -> Optional[str]:
        """원주문번호(ORDR_SN) -> ORDR_DT. 당일 미체결(OTS4296Q23) 역참조. 미발견 None."""
        today = self._today_us()
        rows = self.get_order_status(
            start_date=today, end_date=today, fill_state="2")  # 2=미체결
        target = str(org_ord_no).strip()
        for row in rows:
            if row.get("ord_no") == target:
                return row.get("ordr_dt")
        return None

    def cancel_order(self, code: str, org_ord_no: str, qty: int) -> dict:
        """해외 취소(OTS4201U03). ORDR_DT 는 OTS4296Q23(당일 미체결)로 내부 해결.

        ORDR_DT 미해결 시 취소 TR 을 **전송하지 않고** 실패 dict 반환(blast-radius 0).
        """
        self._require_ready()
        ordr_dt = self._resolve_ordr_dt(org_ord_no)
        if ordr_dt is None:
            return {
                "ord_no": str(org_ord_no),
                "return_code": -1,
                "return_msg": ("ORDR_DT 해결 실패(OTS4296Q23 당일 미체결에 "
                               "원주문번호 없음) — 취소 미전송"),
            }
        fields = build_cancel_input(
            ctno=self._ctno, apno=self._apno, pwd_enc=self._pwd_enc,
            ordr_dt=ordr_dt, ordr_sn=org_ord_no, qty=qty)
        self._request(CANCEL_TR, f"{CANCEL_TR}_in", fields, REQ_ARGS_ORDER,
                      out_rec=f"{CANCEL_TR}_out", out_fields=("ORDR_SN",))
        new_sn = self._out(CANCEL_TR, f"{CANCEL_TR}_out", "ORDR_SN", 0).strip()
        if not new_sn:
            reason = (self._tran_msg or self._last_err()).strip()
            msg = f"취소 거부: {reason}" if reason \
                else "취소 응답에 ORDR_SN 없음(사유 미상)"
            return {"ord_no": str(org_ord_no), "return_code": -1,
                    "return_msg": msg}
        return {"ord_no": new_sn, "return_code": 0, "return_msg": "OK"}
