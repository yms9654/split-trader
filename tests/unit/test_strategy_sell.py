from datetime import datetime

from my_magic.engine.models import (
    EntryMode, OrderType, TrancheStatus, Action,
    LevelConfig, StockConfig, Tranche, Position,
)
from my_magic.engine.strategy import decide


def make_config(sell_enabled=True, buy_enabled=False, max_levels=3):
    levels = {
        1: LevelConfig(1, drop_pct=5.0, profit_pct=6.0, invest_amount=100000),
        2: LevelConfig(2, drop_pct=5.0, profit_pct=2.0, invest_amount=100000),
        3: LevelConfig(3, drop_pct=10.0, profit_pct=3.0, invest_amount=100000),
    }
    return StockConfig(
        stock_code="005930", max_levels=max_levels, entry_mode=EntryMode.AUTO,
        buy_enabled=buy_enabled, sell_enabled=sell_enabled,
        buy_order_type=OrderType.MARKET, sell_order_type=OrderType.MARKET,
        levels=levels,
    )


def hold(level, price, qty=10):
    return Tranche(level=level, status=TrancheStatus.HOLDING, qty=qty,
                   avg_buy_price=price, buy_date=datetime(2025, 1, 1))


def test_sells_tranche_when_profit_target_reached():
    # 2차 매수가 800, profit_pct 2% -> 816 이상이면 매도
    pos = Position("005930", {2: hold(2, 800)})
    decisions = decide(make_config(), pos, price=816)
    assert len(decisions) == 1
    d = decisions[0]
    assert d.action == Action.SELL and d.level == 2 and d.qty == 10
    assert d.order_type == OrderType.MARKET


def test_no_sell_below_target():
    pos = Position("005930", {2: hold(2, 800)})
    assert decide(make_config(), pos, price=815) == []


def test_each_tranche_uses_its_own_profit_pct():
    # 1차가 1000(+6%->1060), 3차가 600(+3%->618). price=620 -> 3차만 매도
    pos = Position("005930", {1: hold(1, 1000), 3: hold(3, 600)})
    decisions = decide(make_config(), pos, price=620)
    assert [(d.level, d.action) for d in decisions] == [(3, Action.SELL)]


def test_multiple_tranches_sell_together_when_all_qualify():
    pos = Position("005930", {1: hold(1, 1000), 2: hold(2, 800)})
    # 1060, 816 둘 다 넘기는 1100
    decisions = decide(make_config(), pos, price=1100)
    assert sorted(d.level for d in decisions) == [1, 2]
    assert all(d.action == Action.SELL for d in decisions)


def test_sell_disabled_yields_no_sell():
    pos = Position("005930", {2: hold(2, 800)})
    assert decide(make_config(sell_enabled=False), pos, price=900) == []


def test_negative_profit_pct_sells_below_avg_as_exit_ladder():
    """음수 profit_pct = 평단 아래 손절 래더(루닛 분할 청산, 2026-07-31 운용).

    깊은 물림 종목을 '오를 때마다 조금씩' 청산하는 설정: 목표가를 평단 아래로
    두어(profit_pct<0) 반등 계단마다 해당 차수를 전량 매도한다. 엔진이 음수
    비율을 지원한다는 회귀 보증 — target = avg×(1+pp/100) 공식 그대로."""
    avg = 29261
    # 계단가 → 정확 비율: pp = (rung/avg - 1)×100 (마이그레이션과 동일 산식 —
    # 근사값 하드코딩 시 round 가 1원 어긋나 계단가에 안 팔릴 수 있다)
    pp = lambda rung: (rung / avg - 1) * 100  # noqa: E731
    levels = {
        1: LevelConfig(1, drop_pct=2.0, profit_pct=pp(10_000), invest_amount=100000),
        2: LevelConfig(2, drop_pct=2.0, profit_pct=pp(12_000), invest_amount=100000),
    }
    cfg = StockConfig("328130", 2, EntryMode.AUTO, False, True,
                      OrderType.MARKET, OrderType.MARKET, levels)
    pos = Position("328130", {1: hold(1, avg, qty=74), 2: hold(2, avg, qty=74)})
    # 1계단(약 10,000)만 도달 → L1만 매도
    decisions = decide(cfg, pos, price=10_000)
    assert [(d.level, d.action, d.qty) for d in decisions] == [(1, Action.SELL, 74)]
    # 2계단(약 12,000) 도달 → 둘 다 매도(각자 전량)
    decisions = decide(cfg, pos, price=12_000)
    assert sorted(d.level for d in decisions) == [1, 2]
    # 미달(9,000) → 매도 없음, buy_enabled=False 라 매수도 없음
    assert decide(cfg, pos, price=9_000) == []
