"""가격 시나리오 정의 + 라이브러리 S1~S6 (스펙 §4.4~4.5).

각 시나리오의 가격열은 의도한 차수 동작을 '실제로' 유발하도록 손으로 계산했다.
ScenarioExpect의 기대치는 엔진 로직(트리거/타깃 계산, 정수 나눗셈 수량)에 맞춰
정확히 산출한 값이다.

엔진 규칙 요약(engine.strategy):
- 최초 진입: entry AUTO & 무보유 → 1차 매수, qty = invest // price.
- 다음차 매수: 현재가 <= round(직전차 평단 * (1 - drop_pct/100)) → 다음차 매수.
- 매도(독립): 현재가 >= round(차수 평단 * (1 + profit_pct/100)) → 그 차수 매도.
- 트레이더는 avg_buy_price 로 '결정 시점 tick가격(d.price)'을 기록한다.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..engine.models import (
    EntryMode, LevelConfig, OrderType, Position, StockConfig, Tranche, TrancheStatus,
)

CODE = "TEST"


@dataclass(frozen=True)
class ScenarioExpect:
    holding_levels: list[int]   # 종료 시점 DB 보유 차수 집합
    realized_total: int         # 실현손익 합(원/센트)
    buy_fills: int              # 브로커 실제 매수 체결 건수
    sell_fills: int             # 브로커 실제 매도 체결 건수
    resting: int                # 미체결 잔류 주문 건수
    broker_qty: int             # 브로커 실제 보유 수량(체결분)


@dataclass
class PriceScenario:
    name: str
    stock_code: str
    ticks: list[int]
    config: StockConfig
    initial_position: Position
    expect: ScenarioExpect
    xfail: bool = False         # S5: 현재 트레이더로 실패(체결확인 갭)


def _levels(spec: dict[int, tuple[float, float, int]]) -> dict[int, LevelConfig]:
    return {lv: LevelConfig(lv, drop, profit, invest)
            for lv, (drop, profit, invest) in spec.items()}


def _config(*, max_levels: int, entry: EntryMode, buy_ot: OrderType,
            sell_ot: OrderType, levels: dict[int, LevelConfig],
            buy: bool = True, sell: bool = True) -> StockConfig:
    return StockConfig(CODE, max_levels, entry, buy, sell, buy_ot, sell_ot, levels)


def _holding(level: int, qty: int, avg: int) -> Tranche:
    return Tranche(level, TrancheStatus.HOLDING, qty, avg)


# --- S1: 계단 하락 → 반등 (순차 매수 → 독립 매도) ---
def s1() -> PriceScenario:
    cfg = _config(max_levels=3, entry=EntryMode.AUTO,
                  buy_ot=OrderType.MARKET, sell_ot=OrderType.MARKET,
                  levels=_levels({1: (10, 10, 10000), 2: (10, 10, 10000),
                                  3: (10, 10, 10000)}))
    # 1000→1차(q10@1000) 900→2차(q11@900) 810→3차(q12@810)
    # 891→3차 매도(t891) 990→2차 매도(t990) 1100→1차 매도(t1100)
    # 실현: (891-810)*12 + (990-900)*11 + (1100-1000)*10 = 972+990+1000 = 2962
    return PriceScenario(
        "S1 계단 하락→반등", CODE, [1000, 900, 810, 891, 990, 1100], cfg,
        Position(CODE, {}),
        ScenarioExpect([], 2962, 3, 3, 0, 0))


# --- S2: 급락 (최저 차수 진입, max_levels에서 멈춤) ---
def s2() -> PriceScenario:
    cfg = _config(max_levels=3, entry=EntryMode.AUTO,
                  buy_ot=OrderType.MARKET, sell_ot=OrderType.MARKET,
                  levels=_levels({1: (10, 10, 10000), 2: (10, 10, 10000),
                                  3: (10, 10, 10000)}))
    # 1000→1차 900→2차 810→3차, 이후 700/600은 4차 없음(max=3) → 무동작
    # 보유 q: 10+11+12 = 33
    return PriceScenario(
        "S2 급락", CODE, [1000, 900, 810, 700, 600], cfg,
        Position(CODE, {}),
        ScenarioExpect([1, 2, 3], 0, 3, 0, 0, 33))


# --- S3: 횡보 (트리거 미도달, 주문 0건) ---
def s3() -> PriceScenario:
    cfg = _config(max_levels=2, entry=EntryMode.AUTO,
                  buy_ot=OrderType.MARKET, sell_ot=OrderType.MARKET,
                  levels=_levels({1: (10, 10, 10000), 2: (10, 10, 10000)}))
    # 시작 1차 보유(q10@1000). 2차 매수선=round(1000*0.9)=900, 1차 매도선=1100.
    # 가격열은 (900, 1100) 밴드 안에서만 등락 → 매수/매도 트리거 미도달 → 주문 0.
    init = Position(CODE, {1: _holding(1, 10, 1000)})
    return PriceScenario(
        "S3 횡보", CODE, [1000, 1050, 970, 1020, 950, 1000], cfg,
        init,
        ScenarioExpect([1], 0, 0, 0, 0, 10))


# --- S4: 급등→되돌림 (전 차수 매도 후 재하락 재매수) ---
def s4() -> PriceScenario:
    cfg = _config(max_levels=2, entry=EntryMode.AUTO,
                  buy_ot=OrderType.MARKET, sell_ot=OrderType.MARKET,
                  levels=_levels({1: (10, 10, 10000), 2: (10, 10, 10000)}))
    # 시작 1차(q10@1000)·2차(q11@900) 보유.
    # 990→2차 매도(t=990) 1100→1차 매도(t=1100) → 전량 매도
    # 1000→AUTO 재진입 1차(q10@1000) 900→2차 재매수(q11@900)
    # 실현: (990-900)*11 + (1100-1000)*10 = 990+1000 = 1990. 종료보유 [1,2] q=21
    init = Position(CODE, {1: _holding(1, 10, 1000), 2: _holding(2, 11, 900)})
    return PriceScenario(
        "S4 급등→되돌림", CODE, [990, 1100, 1000, 900], cfg,
        init,
        ScenarioExpect([1, 2], 1990, 2, 2, 0, 21))


# --- S5: 지정가 미체결 (체결확인으로 정식 pass; 접수≠보유) ---
def s5() -> PriceScenario:
    cfg = _config(max_levels=3, entry=EntryMode.AUTO,
                  buy_ot=OrderType.LIMIT, sell_ot=OrderType.LIMIT,
                  levels=_levels({1: (10, 10, 10000), 2: (10, 10, 10000),
                                  3: (10, 10, 10000)}))
    # 1000 tick에서 1차 지정가 매수 @1000 접수. 이후 1001,1002,1003 은 모두
    # 주문선(1000) 위 → 영원히 미체결. 올바른 기대: 보유 0·실현 0·미체결 1.
    # 체결확인 구현으로 트레이더는 '접수'만 하고 PendingOrder 로 추적 → 체결이 안 되면
    # DB 보유로 기록하지 않는다. 미체결 동안 중복 억제로 재주문도 안 한다. → 정식 pass.
    return PriceScenario(
        "S5 지정가 미체결", CODE, [1000, 1001, 1002, 1003], cfg,
        Position(CODE, {}),
        ScenarioExpect([], 0, 0, 0, 1, 0))


# --- S6: 시장가 즉시체결 (대조군; 접수=체결 일치) ---
def s6() -> PriceScenario:
    cfg = _config(max_levels=3, entry=EntryMode.AUTO,
                  buy_ot=OrderType.MARKET, sell_ot=OrderType.MARKET,
                  levels=_levels({1: (10, 10, 10000), 2: (10, 10, 10000),
                                  3: (10, 10, 10000)}))
    # 1000→1차(q10) 900→2차(q11) 모두 시장가 즉시 체결.
    # DB 보유([1,2], q21) == 브로커 보유(q21) → 접수=체결 대조군.
    return PriceScenario(
        "S6 시장가 즉시체결", CODE, [1000, 900], cfg,
        Position(CODE, {}),
        ScenarioExpect([1, 2], 0, 2, 0, 0, 21))


# --- S7: 지정가 체결(오더북 잔류→다음 tick 체결) 그린 시나리오 ---
def s7() -> PriceScenario:
    cfg = _config(max_levels=2, entry=EntryMode.AUTO,
                  buy_ot=OrderType.LIMIT, sell_ot=OrderType.LIMIT,
                  levels=_levels({1: (10, 10, 10000), 2: (10, 10, 10000)}))
    # 지정가지만 '실제로 체결되는' 경로를 통합 레벨에서 밟는다(S5는 미체결 xfail).
    # t0=1000: 1차 지정가 매수 @1000 접수 → 오더북 잔류(같은 tick 자기체결 금지).
    # t1=1000: 잔류주문이 tick(1000<=1000)에서 '다음 tick'에 비로소 체결.
    #   → 접수(t0)와 체결(t1)의 시간 분리를 실증. 종료 시 DB 보유==브로커 보유(비자명).
    # 2차 매수선=round(1000*0.9)=900, 매도선=round(1000*1.1)=1100 → 추가주문 없음.
    return PriceScenario(
        "S7 지정가 체결", CODE, [1000, 1000], cfg,
        Position(CODE, {}),
        ScenarioExpect([1], 0, 1, 0, 0, 10))


# --- S8: 지정가 지연체결 (접수 → 다음 tick 미체결 → 이후 tick 체결 → confirm 커밋) ---
def s8() -> PriceScenario:
    cfg = _config(max_levels=2, entry=EntryMode.AUTO,
                  buy_ot=OrderType.LIMIT, sell_ot=OrderType.LIMIT,
                  levels=_levels({1: (10, 10, 10000), 2: (10, 10, 10000)}))
    # t0=1000: AUTO 1차 지정가 매수 @1000 접수 → 오더북 잔류(접수≠체결, 보유 기록 안 함).
    # t1=1001: 주문선(1000) 위 → 여전히 미체결. confirm 은 커밋 안 함(중복 억제로 재주문도 X).
    # t2=1000: 가격이 주문선을 지나 체결 → confirm_fills 가 비로소 보유 확정.
    # 종료 시 DB 보유([1], q10) == 브로커 실제 체결 수량(10). 접수(t0)와 체결(t2)의 분리를 실증.
    return PriceScenario(
        "S8 지정가 지연체결", CODE, [1000, 1001, 1000], cfg,
        Position(CODE, {}),
        ScenarioExpect([1], 0, 1, 0, 0, 10))


def library() -> list[PriceScenario]:
    return [s1(), s2(), s3(), s4(), s5(), s6(), s7(), s8()]
