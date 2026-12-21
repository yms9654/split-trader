from datetime import datetime

from my_magic.engine.models import (
    EntryMode, OrderType, TrancheStatus, Action,
    LevelConfig, StockConfig, Tranche, Position,
)
from my_magic.engine.strategy import decide


def cfg():
    levels = {
        1: LevelConfig(1, 5.0, 10.0, 100000),
        2: LevelConfig(2, 5.0, 10.0, 100000),
    }
    return StockConfig("005930", 2, EntryMode.AUTO, True, True,
                       OrderType.MARKET, OrderType.MARKET, levels)


def apply(config, pos, price):
    """decide 결과를 position에 반영(시장가 즉시 체결 가정)."""
    for d in decide(config, pos, price):
        if d.action == Action.BUY:
            pos.tranches[d.level] = Tranche(
                d.level, TrancheStatus.HOLDING, d.qty, d.price, datetime(2025, 1, 1))
        else:  # SELL
            pos.tranches[d.level].status = TrancheStatus.PENDING
            pos.tranches[d.level].qty = 0
    return pos


def test_harvest_cycle():
    c = cfg()
    pos = Position("005930", {})

    apply(c, pos, 1000)               # 1차 진입
    assert pos.holding_levels() == [1]
    assert pos.tranches[1].avg_buy_price == 1000

    apply(c, pos, 950)                # 2차 매수(-5%)
    assert pos.holding_levels() == [1, 2]
    assert pos.tranches[2].avg_buy_price == 950

    apply(c, pos, 1045)               # 2차 +10%(950*1.1=1045) 매도, 1차는 +10%(1100) 미달
    assert pos.holding_levels() == [1]

    apply(c, pos, 950)                # 2차 재매수(다시 -5%)
    assert pos.holding_levels() == [1, 2]
    assert pos.tranches[2].avg_buy_price == 950
