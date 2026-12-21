"""기술적 지표 — 봉 시계열을 받아 값 하나를 내는 순수 함수.

설계: docs/superpowers/specs/2026-09-18-feature-predictive-eval-design.md

**표본이 부족하면 0 이 아니라 None 을 낸다.** 0 으로 뭉개면 그 종목이 '지표값 0'으로
순위에 섞여 들어간다. 재무 지표에서 같은 실수를 한 적이 있다(적자기업의 빈 PER 을 0 으로
읽어 '초저평가'로 통과시킬 뻔했다, 설계서 2026-08-19 §8).

numpy 와 pandas 는 이 프로젝트에 설치돼 있지 않다. 표준 라이브러리만 쓴다.
"""
from __future__ import annotations

import math
import statistics
from typing import Sequence

from .ladder_sim import Bar


def sma_series(values: Sequence[float], window: int) -> list[float | None]:
    """단순이동평균. 창이 차기 전 구간은 None 이다."""
    if window <= 0:
        raise ValueError(f"window 는 1 이상이어야 합니다: {window}")
    out: list[float | None] = []
    total = 0.0
    for i, v in enumerate(values):
        total += v
        if i >= window:
            total -= values[i - window]
        out.append(total / window if i >= window - 1 else None)
    return out


def _closes(bars: Sequence[Bar]) -> list[float]:
    return [b.close for b in bars if b.close > 0]


def disparity(bars: Sequence[Bar], window: int = 200) -> float | None:
    """마지막 종가가 장기 이동평균에서 떨어진 정도(%).

    양수이면 장기 평균 위에 있다는 뜻이다. 사다리는 떨어질수록 더 사는 전략이므로
    진입 시점의 위치가 성과와 관계있는지 확인하기 위한 지표다.
    """
    closes = _closes(bars)
    if len(closes) < window:
        return None
    avg = sum(closes[-window:]) / window
    if avg <= 0:
        return None
    return (closes[-1] / avg - 1) * 100


def trend_slope(bars: Sequence[Bar], fast: int = 20, slow: int = 60) -> float | None:
    """단기 이동평균이 장기 이동평균 위에 있는 정도(%). 중기 추세의 방향이다."""
    closes = _closes(bars)
    if len(closes) < slow:
        return None
    fast_avg = sum(closes[-fast:]) / fast
    slow_avg = sum(closes[-slow:]) / slow
    if slow_avg <= 0:
        return None
    return (fast_avg / slow_avg - 1) * 100


def mean_rsi(bars: Sequence[Bar], period: int = 14) -> float | None:
    """구간 RSI 의 평균. 단순이동평균 방식으로 계산한다.

    Wilder 의 지수평활 방식이 아니라 단순평균을 쓴다. 손으로 검산할 수 있어야
    테스트가 실제로 무언가를 고정하기 때문이다.
    """
    closes = _closes(bars)
    deltas = [b - a for a, b in zip(closes, closes[1:])]
    if len(deltas) < period:
        return None
    values = []
    for i in range(period, len(deltas) + 1):
        window = deltas[i - period:i]
        gain = sum(d for d in window if d > 0) / period
        loss = sum(-d for d in window if d < 0) / period
        if gain == 0 and loss == 0:
            values.append(50.0)           # 변화가 없으면 중립으로 둔다
        elif loss == 0:
            values.append(100.0)
        elif gain == 0:
            values.append(0.0)
        else:
            values.append(100 - 100 / (1 + gain / loss))
    return sum(values) / len(values) if values else None


def mean_bollinger_width(bars: Sequence[Bar], window: int = 20,
                         sigma: float = 2.0) -> float | None:
    """볼린저 밴드폭의 평균(중심선 대비 %). 변동폭이 얼마나 넓은지를 나타낸다."""
    closes = _closes(bars)
    if window < 2 or len(closes) < window:
        return None
    widths = []
    for i in range(window, len(closes) + 1):
        chunk = closes[i - window:i]
        center = sum(chunk) / window
        if center <= 0:
            continue
        widths.append(2 * sigma * statistics.stdev(chunk) / center * 100)
    return sum(widths) / len(widths) if widths else None


def mean_atr_pct(bars: Sequence[Bar], period: int = 14) -> float | None:
    """ATR 을 종가 대비 비율(%)로 낸 값의 평균.

    진폭을 고가와 저가의 차이만으로 재면 갭을 놓친다. 전일 종가와의 차이를 함께 보는
    것이 ATR 이고, 사다리는 갭에서 여러 차수가 한 번에 체결되므로 갭이 중요하다.
    """
    usable = [b for b in bars if b.close > 0]
    if len(usable) < 2 or period < 1:
        return None
    trs = []
    prev_close = None
    for b in usable:
        span = b.high - b.low
        if prev_close is None:
            tr = span
        else:
            tr = max(span, abs(b.high - prev_close), abs(b.low - prev_close))
        trs.append(tr)
        prev_close = b.close
    if len(trs) < period:
        return None
    values = []
    for i in range(period, len(trs) + 1):
        atr = sum(trs[i - period:i]) / period
        close = usable[i - 1].close
        if close > 0:
            values.append(atr / close * 100)
    return sum(values) / len(values) if values else None


def variance_ratio(bars: Sequence[Bar], k: int = 5) -> float | None:
    """분산비. 1 보다 작으면 평균회귀 경향, 1 보다 크면 추세 지속 경향이다.

    k 기간 로그수익률의 분산을 1 기간 로그수익률 분산의 k 배와 비교한다. 무작위
    보행이면 1 이 된다. 사다리는 오르내림을 반복하는 종목에서 돈을 벌기 때문에
    이 값이 작은 쪽이 유리할 것이라는 가설을 세울 수 있다.
    """
    closes = _closes(bars)
    if k < 2 or len(closes) < k * 3:
        return None
    single = [math.log(b / a) for a, b in zip(closes, closes[1:]) if a > 0 and b > 0]
    multi = [math.log(closes[i + k] / closes[i])
             for i in range(len(closes) - k) if closes[i] > 0]
    if len(single) < 2 or len(multi) < 2:
        return None
    base = statistics.variance(single)
    if base <= 0:
        return None                        # 수익률이 일정하면 비율을 정의할 수 없다
    return statistics.variance(multi) / (k * base)


def median_turnover(bars: Sequence[Bar]) -> float | None:
    """거래대금(종가 × 거래량)의 중앙값. 유동성이 얕은 종목을 가려내기 위한 지표다.

    거래량이 전부 0 이면 None 이다. 수집 당시 거래량을 읽지 않았던 자료와, 실제로
    거래가 없었던 종목을 구분하지 못하므로 판단을 보류한다.
    """
    turnovers = [b.close * b.volume for b in bars if b.close > 0 and b.volume > 0]
    if not turnovers:
        return None
    return statistics.median(turnovers)
