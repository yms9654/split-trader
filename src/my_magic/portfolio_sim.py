"""포트폴리오 백테스트 — 여러 종목이 **한 계좌의 현금**을 나눠 쓰는 사다리.

`ladder_sim.simulate` 는 종목마다 따로 돌리고 차수당 1단위로 정규화한다. 돈이 무한하다는
가정이라 "한 종목에 묶인 돈 때문에 다른 종목이 못 산다"는 효과가 전혀 잡히지 않는다.
2026-10-29 실계좌는 남은 차수 예산이 주문가능금액보다 약 2,000만 원 많았고, 앱은 현금이
모자라면 매수를 건너뛴다(pre-order cash gate). 묶인 돈을 푸는 규칙(오래 물린 차수 정리 등)은
이 제약이 있어야 비로소 값이 매겨진다.

모델링 규칙은 ladder_sim 과 같다(즉시 재진입 경로):
  - 한 봉 안에서 매도를 먼저 처리한다. 갭으로 목표를 넘겨 시작하면 시가에 팔린다.
  - 보유 차수가 없으면 1차 진입. 방금 전량청산한 봉이면 청산 체결가에, 아니면 시가에.
  - 다음 차수 트리거 = 직전 보유 차수 매수가 × (1 − 간격). 한 봉에 한 차수만.
여기에 더해:
  - 매수는 **현금이 차수 금액 이상일 때만** 체결한다. 모자라면 건너뛴다(다음 봉에 다시 본다).
  - 같은 날 여러 종목이 사려 하면 처리 순서를 날마다 돌린다 — 고정 순서면 앞 종목만 늘 산다.
  - 매도 비용(수수료+거래세)을 체결 대금에서 뺀다.

묶인 돈 해소 규칙(stale_*): 사다리가 상한 차수까지 찬 채로 `stale_days` 봉이 지나면 작동한다.
  - "cut":       위쪽(먼저 산) `stale_k` 개 차수를 그 봉 시가에 판다(손실 확정).
  - "breakeven": 보유 전체의 평균 매수가 × (1 + stale_margin%) 에 닿으면 전부 판다.
  - "rebound":   위쪽 `stale_k` 개 차수의 목표를 '해소 시작일 종가 × (1 + stale_margin%)' 로 낮춘다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Mapping, Sequence

from .ladder_sim import Bar

STALE_MODES = ("", "cut", "breakeven", "rebound")


@dataclass(frozen=True)
class PortfolioSpec:
    drops: tuple[float, ...]                 # drops[0] 은 쓰지 않는다
    profits: tuple[float, ...]
    amount: float                            # 차수당 금액(원)
    initial_cash: float
    max_levels: int = 0                      # 0 = len(drops)
    sell_cost_pct: float = 0.2               # 매도 대금 대비(거래세+수수료)
    stale_mode: str = ""
    stale_days: int = 120
    stale_k: int = 3
    stale_margin: float = 0.0
    # 사이클 시작 시 간격 배수(과열 시 넓히기 등). (과거 봉) -> 배수. None 이면 1.
    spacing_mult: Callable[[Sequence[Bar]], float] | None = None

    def __post_init__(self) -> None:
        if len(self.drops) != len(self.profits) or not self.drops:
            raise ValueError("drops/profits 길이가 다르거나 비었습니다")
        if self.stale_mode not in STALE_MODES:
            raise ValueError(f"stale_mode 는 {STALE_MODES} 중 하나: {self.stale_mode!r}")

    @property
    def cap(self) -> int:
        return self.max_levels or len(self.drops)


@dataclass
class _Stock:
    qty: list[int]
    px: list[float | None]
    target_override: dict[int, float] = field(default_factory=dict)
    full_since: int | None = None            # 상한 차수까지 찬 봉 번호
    stale_done: bool = False
    mult: float = 1.0                        # 이번 사이클의 간격 배수


@dataclass(frozen=True)
class PortfolioResult:
    final_equity: float
    initial_cash: float
    days: int
    sells: int
    buys: int
    skipped_buys: int                        # 현금 부족으로 건너뛴 매수
    stale_events: int
    stale_loss: float                        # 해소 규칙으로 확정한 손실(원, 음수)
    max_drawdown_pct: float
    avg_cash_pct: float                      # 평균 현금 비중
    equity_curve: tuple[float, ...] = ()

    @property
    def total_return_pct(self) -> float:
        return (self.final_equity / self.initial_cash - 1) * 100

    @property
    def cagr_pct(self) -> float:
        years = self.days / 245
        if years <= 0 or self.final_equity <= 0:
            return 0.0
        return ((self.final_equity / self.initial_cash) ** (1 / years) - 1) * 100


def _align(series: Mapping[str, Sequence[Bar]], since: str, until: str):
    """봉 시각(ts 전체) 합집합 위에 종목별 봉을 맞춘다. 그 시각 봉이 없는 종목은 None.

    ts 전체로 맞추므로 일봉(YYYYMMDD)과 분봉(YYYYMMDDHHMMSS) 모두 된다. since/until 은
    날짜(앞 8자리)로 비교한다.
    """
    by_code = {c: {b.ts: b for b in bars} for c, bars in series.items()}
    stamps = sorted({t for m in by_code.values() for t in m
                     if (not since or t[:8] >= since) and (not until or t[:8] < until)})
    return stamps, by_code


def simulate_portfolio(series: Mapping[str, Sequence[Bar]], spec: PortfolioSpec, *,
                       since: str = "", until: str = "") -> PortfolioResult:
    codes = sorted(series)
    n = spec.cap
    dates, by_code = _align(series, since, until)
    hist: dict[str, list[Bar]] = {c: [b for b in series[c] if since and b.ts[:8] < since]
                                  for c in codes}
    st = {c: _Stock([0] * n, [None] * n) for c in codes}
    last_close: dict[str, float] = {}
    cash = spec.initial_cash
    sells = buys = skipped = stale_events = 0
    stale_loss = 0.0
    curve: list[float] = []
    cash_share = 0.0
    keep = 1 - spec.sell_cost_pct / 100

    def sell(s: _Stock, k: int, fill: float) -> float:
        nonlocal cash, sells
        proceeds = s.qty[k] * fill * keep
        pnl = proceeds - s.qty[k] * s.px[k]
        cash += proceeds
        s.qty[k], s.px[k] = 0, None
        s.target_override.pop(k, None)
        sells += 1
        return pnl

    for di, d in enumerate(dates):
        today = [(c, by_code[c].get(d)) for c in codes]
        # 1) 매도 — 종목 순서는 현금에 영향이 없다(매도는 현금을 늘리기만 한다)
        exits: dict[str, float | None] = {}
        for c, b in today:
            if b is None:
                continue
            s = st[c]
            fills = []
            for k in range(n):
                if s.px[k] is None:
                    continue
                target = s.target_override.get(k, s.px[k] * (1 + spec.profits[k] / 100))
                if b.high < target:
                    continue
                fill = b.open if b.open >= target else target
                overridden = k in s.target_override
                pnl = sell(s, k, fill)
                if overridden:
                    stale_loss += min(pnl, 0.0)
                fills.append(fill)
            # 해소 규칙
            held = [k for k in range(n) if s.px[k] is not None]
            # 상한까지 찬 기간을 센다. 해소 규칙이 한 번 작동하면(stale_done) 보유가 다 팔릴
            # 때까지 유지한다 — 가장 깊은 차수가 +익절로 먼저 팔려도 위쪽 차수는 여전히 물려 있다.
            if held and held[-1] == n - 1:
                if s.full_since is None:
                    s.full_since = di
            else:
                s.full_since = None
            if not held:
                s.stale_done = False
            if (spec.stale_mode and held and s.full_since is not None
                    and not s.stale_done and di - s.full_since >= spec.stale_days):
                s.stale_done = True
                stale_events += 1
                if spec.stale_mode == "cut":
                    for k in held[:spec.stale_k]:
                        stale_loss += min(sell(s, k, b.open), 0.0)
                        fills.append(b.open)
                elif spec.stale_mode == "rebound":
                    for k in held[:spec.stale_k]:
                        s.target_override[k] = b.close * (1 + spec.stale_margin / 100)
            if (spec.stale_mode == "breakeven" and s.stale_done
                    and any(p is not None for p in s.px)):
                q = sum(s.qty)
                avg = sum(s.qty[k] * s.px[k] for k in range(n) if s.px[k] is not None) / q
                target = avg * (1 + spec.stale_margin / 100)
                if b.high >= target:
                    fill = b.open if b.open >= target else target
                    for k in range(n):
                        if s.px[k] is not None:
                            stale_loss += min(sell(s, k, fill), 0.0)
                    fills.append(fill)
            exits[c] = max(fills) if fills and all(p is None for p in s.px) else None

        # 2) 매수 — 처리 순서를 날마다 돌린다
        rot = di % len(codes)
        for c, b in today[rot:] + today[:rot]:
            if b is None:
                continue
            s = st[c]
            held = [k for k in range(n) if s.px[k] is not None]
            if not held:
                price = exits.get(c) or b.open
                level = 0
                s.mult = spec.spacing_mult(hist[c]) if spec.spacing_mult else 1.0
                s.full_since, s.stale_done = None, False
            else:
                deepest = held[-1]
                level = deepest + 1
                if level >= n:
                    continue
                trigger = s.px[deepest] * (1 - spec.drops[level] * s.mult / 100)
                if b.low > trigger:
                    continue
                price = min(trigger, b.open)
            qty = int(spec.amount // price)
            if qty <= 0:
                continue
            if cash < qty * price:
                skipped += 1
                continue
            cash -= qty * price
            s.qty[level], s.px[level] = qty, price
            buys += 1

        for c, b in today:
            if b is not None:
                hist[c].append(b)
                last_close[c] = b.close
        equity = cash + sum(st[c].qty[k] * last_close.get(c, 0.0)
                            for c in codes for k in range(n) if st[c].px[k] is not None)
        curve.append(equity)
        cash_share += cash / equity if equity > 0 else 0.0

    peak, mdd = 0.0, 0.0
    for e in curve:
        peak = max(peak, e)
        if peak > 0:
            mdd = min(mdd, e / peak - 1)
    return PortfolioResult(
        final_equity=curve[-1] if curve else spec.initial_cash,
        initial_cash=spec.initial_cash, days=len({d[:8] for d in dates}), sells=sells, buys=buys,
        skipped_buys=skipped, stale_events=stale_events, stale_loss=stale_loss,
        max_drawdown_pct=mdd * 100, avg_cash_pct=cash_share / max(len(dates), 1) * 100,
        equity_curve=tuple(curve))
