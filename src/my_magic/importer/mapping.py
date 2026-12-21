"""매직스플릿 DB 행(dict) → my_magic 도메인 모델 (순수 변환).

통화: US 매직스플릿 DB는 금액/가격을 USD 소수(예 158.32, 623.185)로 저장.
도메인 모델의 money는 정수 USD 센트(×100). float 오차를 피하려고 Decimal로
round-half-up 변환한다(예 623.185 → 62319).
"""
from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

from ..engine.models import (
    EntryMode, OrderType, TrancheStatus, MAX_TRANCHE_CAP,
    LevelConfig, StockConfig, ProfitBooster, Tranche, RealizedTrade,
)

log = logging.getLogger("my_magic.importer")

_ORDER_TYPE = {"PENDING": OrderType.LIMIT, "MARKET": OrderType.MARKET}
_CENT = Decimal("1")


def _to_cents(value) -> int:
    """USD 소수(문자열/실수) → 정수 센트. round-half-up(158.32→15832, 623.185→62319)."""
    return int((Decimal(str(value)) * 100).quantize(_CENT, rounding=ROUND_HALF_UP))


def _money(value, currency: str) -> int:
    """원본 금액 → 엔진 정수 금액. USD=센트(×100), KRW=원(1:1, 반올림).

    국내(KRW)는 브로커(키움) 시세가 원 정수 1:1 이므로 임포트도 1:1 이어야
    수량계산(투자금/가격)·비교가 맞는다. ×100(센트) 변환은 미국(USD) 전용.
    """
    if currency == "KRW":
        return int(Decimal(str(value)).quantize(_CENT, rounding=ROUND_HALF_UP))
    return _to_cents(value)


def _order_type(value: str, *, field: str, code: str) -> OrderType:
    v = (value or "").strip().upper()
    if v not in _ORDER_TYPE:
        # 무음 강등 금지 — 잘못된 주문타입은 잘못된 매매로 직결되므로 명시적 실패
        raise ValueError(f"{code}: 알 수 없는 {field} 주문타입={value!r}")
    return _ORDER_TYPE[v]


def _yn(value: str) -> bool:
    return (value or "").strip().upper() == "Y"


def _parse_dt(date_int: int, time_int: int) -> datetime:
    """tr_date(yyyymmdd) + tr_time(hhmmss, 앞자리0 유실) → datetime."""
    d = str(int(date_int))
    t = str(int(time_int)).zfill(6)
    return datetime(int(d[0:4]), int(d[4:6]), int(d[6:8]),
                    int(t[0:2]), int(t[2:4]), int(t[4:6]))


def map_stock_config(row: dict, *, currency: str = "USD") -> StockConfig:
    code = row["ac_code"]
    raw_max = int(row["ac_max_buycount"])
    # 최대 차수 상한(10) 강제: 원본이 더 크면 클램프하고 초과 차수는 무시한다.
    max_levels = min(MAX_TRANCHE_CAP, raw_max)
    if raw_max > MAX_TRANCHE_CAP:
        log.warning("%s: ac_max_buycount=%d → 최대 차수 상한 %d로 제한",
                    code, raw_max, MAX_TRANCHE_CAP)
    levels: dict[int, LevelConfig] = {}
    for lvl in range(1, max_levels + 1):
        per_key = f"ac_buy_{lvl}st_per"
        sell_key = f"ac_sell_{lvl}st_per"
        # 1차 투자금 컬럼 없음 → ac_buy_2st_money 사용(전 차수 동일값)
        money_key = f"ac_buy_{lvl}st_money" if lvl >= 2 else "ac_buy_2st_money"
        for k in (per_key, sell_key, money_key):
            if k not in row.keys():
                raise ValueError(
                    f"{code}: ac_max_buycount={max_levels}인데 {lvl}차 컬럼 {k}이 "
                    f"DB에 없습니다(지원 차수 초과)."
                )
        levels[lvl] = LevelConfig(lvl, abs(float(row[per_key])),
                                  float(row[sell_key]), _money(row[money_key], currency))

    pb = None
    if "ac_pb_yn" in row.keys():
        pb = ProfitBooster(
            enabled=_yn(row["ac_pb_yn"]),
            trigger_pct=float(row["ac_pb_per"]),
            amount=_money(row["ac_pb_money"], currency),
            order_type=_order_type(row["ac_pb_ordertype"], field="수익부스터", code=code),
            window_days=int(row["ac_pb_day"]),
        )

    mode_raw = (row["ac_mode"] or "").strip().upper()
    try:
        entry_mode = EntryMode(mode_raw)
    except ValueError:
        raise ValueError(f"{code}: 알 수 없는 ac_mode={row['ac_mode']!r}") from None

    return StockConfig(
        stock_code=code,
        max_levels=max_levels,
        entry_mode=entry_mode,
        buy_enabled=_yn(row["ac_buy_yn"]),
        sell_enabled=_yn(row["ac_sell_yn"]),
        buy_order_type=_order_type(row["ac_buy_ordertype"], field="매수", code=code),
        sell_order_type=_order_type(row["ac_sell_ordertype"], field="매도", code=code),
        levels=levels,
        profit_booster=pb,
    )


def map_tranche(row: dict, *, currency: str = "USD") -> Tranche:
    qty = int(row["tr_count"])
    # 금액→엔진단위 후 수량으로 나눠 평단(/주). qty==0이면 평단가 컬럼 fallback.
    avg = (round(_money(row["tr_buy_money"], currency) / qty) if qty
           else _money(row["tr_avr_price"], currency))
    return Tranche(
        level=int(row["tr_num"]),
        status=TrancheStatus.HOLDING,
        qty=qty,
        avg_buy_price=avg,
        buy_date=_parse_dt(row["tr_date"], row["tr_time"]),
        buy_key=str(row["tr_buykey"]),
    )


def map_realized(row: dict, *, currency: str = "USD") -> RealizedTrade:
    return RealizedTrade(
        stock_code=row["ht_code"],
        level=int(row["ht_num"]),
        side=(row["ht_buy_sell"] or "").strip().upper(),
        qty=int(row["ht_count"]),
        price=_money(row["ht_avr_price"], currency),
        amount=_money(row["ht_buysell_money"], currency),
        profit_money=_money(row["ht_profit_money"], currency),
        profit_pct=float(row["ht_profit_per"]),
        traded_at=_parse_dt(row["ht_date"], row["ht_time"]),
        buy_key=str(row["ht_buykey"]),
    )
