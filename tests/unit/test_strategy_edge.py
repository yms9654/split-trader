from datetime import datetime

from my_magic.engine.models import (
    EntryMode, OrderType, TrancheStatus,
    LevelConfig, StockConfig, Tranche, Position,
)
from my_magic.engine.strategy import decide


def hold(level, price, qty=10):
    return Tranche(level, TrancheStatus.HOLDING, qty, price, datetime(2025, 1, 1))


def _cfg(invest_amount, entry=EntryMode.AUTO, max_levels=2):
    levels = {
        1: LevelConfig(1, 5.0, 6.0, invest_amount),
        2: LevelConfig(2, 5.0, 6.0, invest_amount),
    }
    return StockConfig("005930", max_levels, entry, True, True,
                       OrderType.MARKET, OrderType.MARKET, levels)


def test_no_entry_when_invest_amount_below_price():
    # 투자금 900 < 가격 1000 -> qty 0 -> 진입 의도 없음
    pos = Position("005930", {})
    assert decide(_cfg(invest_amount=900), pos, price=1000) == []


def test_no_next_buy_when_invest_amount_below_price():
    # 1차 보유, 2차 트리거(950) 도달했지만 투자금 900 < 950 -> qty 0 -> 매수 없음
    pos = Position("005930", {1: hold(1, 1000)})
    assert decide(_cfg(invest_amount=900), pos, price=950) == []
