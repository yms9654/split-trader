"""종목 적합도 지표 — 가격열만 받는 순수 함수.

분할매매는 오르내림을 반복하는 종목에서 돈을 번다. 교착 4종목(2026-08-12 회고)은
라운드트립이 부족해서가 아니라 '한 방향으로 -35~-40% 직행'해 사다리를 통째로
뚫려서 자금이 묶였다.

**사다리가 견디는 바닥은 -35.13% 다. -42% 가 아니다.** 42 는 `drop_pct` 의 산술합일
뿐이고, 트리거는 직전 보유 차수의 **체결가**에 곱하므로 복리다(`engine/strategy.py`,
`ladder_sim.py`). 0.98³ × 0.96² × 0.94² × 0.92² = 0.648713 → 10차수는 1차수가 대비
-35.13%. 그래서 위 -35~-40% 직행은 사다리를 아슬아슬하게가 아니라 확실히 뚫은 것이다.

longest_decline 은 이 판정에 쓰지 않는다 — '반등 없이 연속 하락'이라 중간에 오르는
날이 하루만 끼어도 구간이 리셋돼 실제 낙폭을 가린다. 게이트는 max_drawdown 쪽이다
(설계서 2026-08-19-stock-fitness-diagnosis-design.md §4).
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass


def round_trips(closes: list[int], drop_pct: float = 2.0,
                profit_pct: float = 2.0) -> int:
    """-drop_pct 하락(매수) 후 +profit_pct 반등(익절) 사이클 횟수.

    사다리 1차수 하나를 흉내낸다. 직전 고점에서 drop_pct 빠지면 '매수'로 보고,
    그 가격에서 profit_pct 오르면 '익절'로 세고 상태를 초기화한다.
    """
    n = 0
    peak = None
    entry = None
    for p in closes:
        if p <= 0:
            continue
        if entry is None:
            peak = p if peak is None else max(peak, p)
            if peak and p <= peak * (1 - drop_pct / 100):
                entry = p
        else:
            if p >= entry * (1 + profit_pct / 100):
                n += 1
                entry = None
                peak = p
            else:
                entry = min(entry, p)     # 더 빠지면 매수가를 낮춰 잡는다
    return n


def max_drawdown(closes: list[int]) -> float:
    """고점 대비 최대 낙폭(%). 하락이 없으면 0.0."""
    worst = 0.0
    peak = None
    for p in closes:
        if p <= 0:
            continue
        peak = p if peak is None else max(peak, p)
        worst = min(worst, (p - peak) / peak * 100)
    return round(worst, 4)


def longest_decline(closes: list[int]) -> float:
    """반등 없이 연속으로 떨어진 최대 폭(%). 반등이 끼면 구간이 끊긴다."""
    worst = 0.0
    start = None
    prev = None
    for p in closes:
        if p <= 0:
            continue
        if prev is None:
            start, prev = p, p
            continue
        if p < prev:
            worst = min(worst, (p - start) / start * 100)
        else:
            start = p                      # 반등 → 구간 리셋
        prev = p
    return round(worst, 4)


def daily_volatility(closes: list[int]) -> float:
    """구간 수익률의 표준편차(%). 표본이 2개 미만이면 0.0."""
    rets = [(b - a) / a * 100 for a, b in zip(closes, closes[1:]) if a > 0 and b > 0]
    if len(rets) < 2:
        return 0.0
    return round(statistics.stdev(rets), 4)


@dataclass(frozen=True)
class Fitness:
    code: str
    round_trips_per_year: float
    mdd_pct: float
    longest_decline_pct: float
    volatility_pct: float
    min_bars: int
    day_bars: int


def evaluate(code: str, day_closes: list[int], min_closes: list[int], *,
             bars_per_year: float) -> Fitness:
    """일봉으로 물림 지표를, 분봉으로 라운드트립을 낸다.

    bars_per_year: 분봉 표본을 연 환산하기 위한 1년치 봉 수(5분봉이면 78×245).
    """
    trips = round_trips(min_closes)
    scale = (bars_per_year / len(min_closes)) if min_closes else 0.0
    return Fitness(
        code=code,
        round_trips_per_year=round(trips * scale, 1),
        mdd_pct=max_drawdown(day_closes),
        longest_decline_pct=longest_decline(day_closes),
        volatility_pct=daily_volatility(day_closes),
        min_bars=len(min_closes),
        day_bars=len(day_closes),
    )
