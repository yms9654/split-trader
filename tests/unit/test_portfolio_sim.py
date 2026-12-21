"""portfolio_sim — 한 계좌 현금을 나눠 쓰는 사다리 백테스트."""
from __future__ import annotations

import pytest

from my_magic.ladder_sim import Bar, LadderSpec, simulate
from my_magic.portfolio_sim import PortfolioSpec, simulate_portfolio

DROPS = (0.0, 10.0, 10.0)
PROFITS = (5.0, 5.0, 5.0)


def _bars(prices, start=20260101):
    """(open, low, high, close) 튜플 또는 단일 가격(평탄 봉)."""
    out = []
    for i, p in enumerate(prices):
        o, lo, hi, c = p if isinstance(p, tuple) else (p, p, p, p)
        out.append(Bar(str(start + i), o, lo, hi, c))
    return out


def _spec(**kw):
    base = dict(drops=DROPS, profits=PROFITS, amount=1000.0, initial_cash=10_000.0,
                sell_cost_pct=0.0)
    base.update(kw)
    return PortfolioSpec(**base)


def test_single_stock_cycle_matches_ladder_sim_in_won():
    """돈이 넉넉하고 수량이 나누어떨어지면 ladder_sim 의 실현손익(단위)과 원화 손익이 같다."""
    bars = _bars([100, 100, (100, 89, 100, 90), (90, 90, 95, 95), (95, 95, 106, 105)])
    r = simulate_portfolio({"A": bars}, _spec(amount=900.0))
    u = simulate(bars, LadderSpec(drops=DROPS, profits=PROFITS))
    # 1차 100(9주), 2차 90(10주) → 94.5 매도 → 2차 90 재매수 → 시가 95 매도, 1차 105 매도
    assert r.final_equity - 10_000 == pytest.approx(u.realised * 900)
    assert r.final_equity - 10_000 == pytest.approx(10 * 4.5 + 10 * 5 + 9 * 5)
    assert r.buys == 4 and r.sells == 3


def test_cash_gate_skips_buy_and_counts():
    bars = _bars([100, (100, 89, 100, 90)])
    r = simulate_portfolio({"A": bars}, _spec(initial_cash=1500.0))
    assert r.buys == 1 and r.skipped_buys == 1


def test_freed_cash_lets_other_stock_buy():
    """A 가 팔아 생긴 현금으로 같은 날 B 가 산다(매도 먼저)."""
    a = _bars([100, (100, 100, 105, 105)])
    b = _bars([200, 200])
    r = simulate_portfolio({"A": a, "B": b}, _spec(initial_cash=1000.0))
    # 첫날: 현금 1000 → 한 종목만 1차 진입 가능, 둘째 날 A 매도 후 B 진입
    assert r.skipped_buys >= 1
    assert r.buys >= 2


def test_sell_cost_reduces_proceeds():
    bars = _bars([100, (100, 100, 105, 105)])
    free = simulate_portfolio({"A": bars}, _spec())
    taxed = simulate_portfolio({"A": bars}, _spec(sell_cost_pct=0.2))
    assert taxed.final_equity < free.final_equity


def _stuck(n_flat=5):
    # 1→2→3차까지 차고 바닥에서 머문다
    return _bars([100, (100, 89, 100, 90), (90, 80, 90, 81)] + [81] * n_flat
                 + [(81, 81, 92, 92)])


def test_cut_sells_top_levels_after_stale_days():
    r = simulate_portfolio({"A": _stuck()}, _spec(stale_mode="cut", stale_days=3, stale_k=1))
    assert r.stale_events == 1
    assert r.stale_loss < 0                      # 1차(100)를 81에 판 손실


def test_breakeven_exits_rest_at_average():
    """남은 보유의 평균 매수가에 닿으면 전부 판다. 깊은 차수가 먼저 +익절로 빠지면 남은
    차수만의 평균이 기준이다(장중엔 낮은 목표부터 닿는다)."""
    bars = _stuck()[:-1] + _bars([(81, 81, 100, 100)], start=20260201)
    r = simulate_portfolio({"A": bars}, _spec(stale_mode="breakeven", stale_days=3))
    base = simulate_portfolio({"A": bars}, _spec())
    assert r.stale_events == 1
    assert base.sells == 2                       # 3차 85.05, 2차 94.5
    assert r.sells == 3                          # + 1차를 남은 평균(100)에 본전 매도
    assert r.stale_loss == pytest.approx(0.0)


def test_rebound_lowers_top_targets():
    r = simulate_portfolio({"A": _stuck()},
                           _spec(stale_mode="rebound", stale_days=3, stale_k=1, stale_margin=10))
    assert r.stale_events == 1 and r.stale_loss < 0      # 81*1.1=89.1 에서 1차(100) 손실 매도


def test_no_stale_before_days():
    r = simulate_portfolio({"A": _stuck(1)}, _spec(stale_mode="cut", stale_days=10))
    assert r.stale_events == 0


def test_spacing_mult_widens_triggers():
    bars = _bars([100, (100, 89, 100, 90)])
    wide = simulate_portfolio({"A": bars}, _spec(spacing_mult=lambda h: 2.0))
    assert wide.buys == 1                         # 트리거 80 → 90 에선 안 산다
    assert simulate_portfolio({"A": bars}, _spec()).buys == 2


def test_invalid_spec():
    with pytest.raises(ValueError):
        _spec(stale_mode="nope")
    with pytest.raises(ValueError):
        PortfolioSpec(drops=(0.0,), profits=(1.0, 2.0), amount=1, initial_cash=1)


def test_minute_bars_align_by_full_timestamp():
    """분봉은 같은 날 여러 봉 — 날짜로 뭉치지 않고 봉마다 처리한다. days 는 거래일 수."""
    m = [Bar("20260105090000", 100, 100, 100, 100), Bar("20260105090500", 100, 100, 105, 105),
         Bar("20260105091000", 105, 105, 105, 105), Bar("20260106090000", 105, 105, 111, 110)]
    r = simulate_portfolio({"A": m}, _spec())
    assert r.sells == 2                  # 09:05 에 100→105, 다음 날 105→110.25
    assert r.days == 2
