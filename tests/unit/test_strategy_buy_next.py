from datetime import datetime

from my_magic.engine.models import (
    EntryMode, OrderType, TrancheStatus, Action,
    LevelConfig, StockConfig, Tranche, Position,
)
from my_magic.engine.strategy import decide


def cfg(buy_enabled=True, sell_enabled=False, max_levels=3, entry=EntryMode.AUTO):
    levels = {
        1: LevelConfig(1, drop_pct=5.0, profit_pct=6.0, invest_amount=100000),
        2: LevelConfig(2, drop_pct=5.0, profit_pct=2.0, invest_amount=100000),
        3: LevelConfig(3, drop_pct=10.0, profit_pct=3.0, invest_amount=100000),
    }
    return StockConfig("005930", max_levels, entry, buy_enabled, sell_enabled,
                       OrderType.MARKET, OrderType.MARKET, levels)


def hold(level, price, qty=10):
    return Tranche(level, TrancheStatus.HOLDING, qty, price, datetime(2025, 1, 1))


def test_buys_next_level_on_drop():
    # 1차 1000 보유, 2차 drop 5% -> 950 이하에서 2차 매수
    pos = Position("005930", {1: hold(1, 1000)})
    decisions = decide(cfg(), pos, price=950)
    assert len(decisions) == 1
    d = decisions[0]
    assert d.action == Action.BUY and d.level == 2
    assert d.qty == 100000 // 950  # invest_amount // price
    assert d.order_type == OrderType.MARKET


def test_no_buy_above_drop_trigger():
    pos = Position("005930", {1: hold(1, 1000)})
    assert decide(cfg(), pos, price=951) == []


def test_uses_next_level_drop_pct():
    # 2차 보유 800, 3차 drop 10% -> 720 이하에서 3차 매수
    pos = Position("005930", {1: hold(1, 1000), 2: hold(2, 800)})
    assert decide(cfg(), pos, price=720)[0].level == 3
    assert decide(cfg(), pos, price=721) == []


def test_no_buy_past_max_levels():
    pos = Position("005930", {1: hold(1, 1000), 2: hold(2, 800), 3: hold(3, 600)})
    assert decide(cfg(max_levels=3), pos, price=1) == []


def test_buy_disabled_yields_no_buy():
    pos = Position("005930", {1: hold(1, 1000)})
    assert decide(cfg(buy_enabled=False), pos, price=900) == []
