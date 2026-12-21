from my_magic.engine.models import (
    EntryMode, OrderType, Action, LevelConfig, StockConfig, Position,
)
from my_magic.engine.strategy import decide


def cfg(entry, buy_enabled=True):
    levels = {1: LevelConfig(1, 5.0, 6.0, 100000)}
    return StockConfig("005930", 1, entry, buy_enabled, False,
                       OrderType.MARKET, OrderType.MARKET, levels)


def test_auto_enters_level1_when_flat():
    pos = Position("005930", {})
    decisions = decide(cfg(EntryMode.AUTO), pos, price=1000)
    assert len(decisions) == 1
    d = decisions[0]
    assert d.action == Action.BUY and d.level == 1 and d.qty == 100


def test_manual_does_not_auto_enter():
    pos = Position("005930", {})
    assert decide(cfg(EntryMode.MANUAL), pos, price=1000) == []


def test_no_entry_when_buy_disabled():
    pos = Position("005930", {})
    assert decide(cfg(EntryMode.AUTO, buy_enabled=False), pos, price=1000) == []
