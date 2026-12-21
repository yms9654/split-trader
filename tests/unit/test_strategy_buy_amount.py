"""전역 매수금액 오버라이드: decide(buy_amount=)가 주어지면 종목별 invest_amount
대신 그 공통 금액으로 매수 수량을 계산한다."""
from my_magic.engine.models import (
    EntryMode, OrderType, LevelConfig, StockConfig, Position, Tranche, TrancheStatus,
)
from my_magic.engine.strategy import decide


def _cfg():
    levels = {1: LevelConfig(1, 5.0, 10.0, 100000),
              2: LevelConfig(2, 5.0, 10.0, 100000)}
    return StockConfig("005930", 2, EntryMode.AUTO, True, True,
                       OrderType.MARKET, OrderType.MARKET, levels)


def test_first_buy_uses_global_amount_when_given():
    # 무보유 AUTO: buy_amount=50000, price=1000 → qty=50 (config 100000 아님)
    d = decide(_cfg(), Position("005930", {}), 1000, buy_amount=50000)
    assert len(d) == 1 and d[0].qty == 50


def test_next_buy_uses_global_amount_when_given():
    # 1차 보유(@1000), price=940(≤ 950 트리거) → 2차 매수, buy_amount=30000 → qty=31
    pos = Position("005930", {1: Tranche(1, TrancheStatus.HOLDING, 100, 1000)})
    d = decide(_cfg(), pos, 940, buy_amount=30000)
    assert len(d) == 1 and d[0].level == 2 and d[0].qty == 30000 // 940


def test_none_buy_amount_falls_back_to_config():
    # buy_amount 미지정이면 기존 config.invest_amount(100000) 사용
    d = decide(_cfg(), Position("005930", {}), 1000)
    assert d[0].qty == 100000 // 1000
