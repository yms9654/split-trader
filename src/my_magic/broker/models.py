"""공용 브로커 데이터 모델 (정본).

키움/하나 등 증권사 어댑터가 공유하는 반환 타입.
증권사 고유 타입(키움 Token/KiwoomError 등)은 각 어댑터 패키지에 유지한다.

주의(순환 import 회피): 이 모듈은 어떤 어댑터 패키지(kiwoom/hana)도 import 하지 않는다.
어댑터가 broker 를 import 하는 단방향 의존만 허용한다.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Quote:
    stock_code: str
    price: int
    name: str = ""          # 종목명
    base_price: int = 0     # 기준가(전일종가) — 등락률 계산용


@dataclass(frozen=True)
class Holding:
    stock_code: str
    qty: int
    avg_price: int


@dataclass(frozen=True)
class OrderResult:
    ord_no: str
    return_code: int
    return_msg: str


@dataclass(frozen=True)
class Tick:
    stock_code: str
    price: int


@dataclass(frozen=True)
class OrderStatus:
    """체결확인(하나 OTS4296Q23) 1행. 하나 전용 조회 결과.

    통화 경계: fill_price 는 정수 센트(HanaClient 경계에서 USD→센트 변환).
    """
    ordr_dt: str            # 주문일자 YYYYMMDD (미국장 기준)
    ord_no: str             # 주문번호(ORDR_SN)
    stock_code: str         # 종목코드(OVRS_SMBL_CD)
    order_qty: int          # 주문수량(ORDR_QNT)
    filled_qty: int         # 체결수량(CNCS_QNT)
    fill_price: int         # 체결단가(센트) — OSTK_CNCS_PRC(USD) → 센트
    remain_qty: int         # 미체결잔량(ORDR_RMN_QNT)
    status_code: str        # 주문상태코드(OSTK_ORDR_STTS_DCD)
    status_name: str        # 주문상태명(OSTK_ORDR_STTS_NM)
    reject_reason: str      # 거부사유(OSTK_ORDR_RJCT_RSN_CTNS)


@dataclass(frozen=True)
class PendingOrder:
    """접수 성공했으나 아직 체결확인되지 않은 주문(체결확인 폴링 추적 단위).

    _execute 접수 시 생성·영속화되고, confirm_fills 스윕에서 OrderStatus 와
    ord_no 로 매칭되어 전량체결이면 커밋 후 제거된다. tranche 상태는 이 시점엔
    건드리지 않는다(접수≠체결).
    """
    ord_no: str          # 브로커 주문번호(체결 매칭 키)
    stock_code: str
    level: int           # 차수(1..N)
    side: str            # "BUY" | "SELL"
    qty: int             # 주문수량
    price: int           # 주문단가(지정가) 또는 접수시 참조가(시장가)
    order_type: str      # "LIMIT" | "MARKET"
    placed_at: str       # ISO8601 접수시각
    # 접수 당시 라우팅(KRX/SOR/NXT). 취소는 원주문이 실제로 얹힌 거래소로 내야
    # 한다 — SOR 로 낸 주문을 SOR 로 취소하면 거부된다(2026-08-03 실측:
    # "[571412] SOR정정 및 취소주문은 원주문이 SOR주문인 경우 가능합니다").
    # 빈 문자열이면 기존 동작(KRX).
    venue: str = ""
