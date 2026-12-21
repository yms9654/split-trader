from datetime import datetime

from my_magic.engine.models import (
    EntryMode, OrderType, TrancheStatus, Action,
    LevelConfig, StockConfig, Tranche, Position,
)
from my_magic.engine.strategy import decide


def hold(level, price, qty=10):
    return Tranche(level, TrancheStatus.HOLDING, qty, price, datetime(2025, 1, 1))


def cfg(levels, max_levels=None, entry=EntryMode.AUTO, buy=True, sell=True):
    return StockConfig("005930", max_levels or len(levels), entry, buy, sell,
                       OrderType.MARKET, OrderType.MARKET, levels)


# --- #1: price <= 0 must not raise (ZeroDivisionError guard) ---

def test_zero_price_on_entry_returns_empty():
    levels = {1: LevelConfig(1, 5.0, 6.0, 100000)}
    assert decide(cfg(levels), Position("005930", {}), price=0) == []


def test_zero_price_on_next_buy_returns_empty():
    levels = {1: LevelConfig(1, 5.0, 6.0, 100000), 2: LevelConfig(2, 5.0, 6.0, 100000)}
    pos = Position("005930", {1: hold(1, 1000)})
    assert decide(cfg(levels), pos, price=0) == []


def test_negative_price_returns_empty():
    levels = {1: LevelConfig(1, 5.0, 6.0, 100000)}
    assert decide(cfg(levels), Position("005930", {}), price=-5) == []


# --- 눌림목 재진입 (완전 청산 후 재매수) ---

def test_reentry_immediate_when_pullback_disabled():
    """pullback 0(기본): 청산 후 즉시 1차 재진입(종전 동작 불변)."""
    levels = {1: LevelConfig(1, 5.0, 6.0, 100000)}
    d = decide(cfg(levels), Position("005930", {}), price=1000)
    assert len(d) == 1 and d[0].action == Action.BUY and d[0].level == 1


def test_reentry_waits_for_pullback():
    """pullback 3%, 마지막청산가 1000 → 970 이하로 눌려야 1차 재진입."""
    levels = {1: LevelConfig(1, 5.0, 6.0, 100000)}
    # 980 > 970(임계) → 재진입 안 함
    assert decide(cfg(levels), Position("005930", {}), price=980,
                  reentry_pullback_pct=3.0, last_exit_price=1000) == []
    # 970 ≤ 970 → 재진입
    d = decide(cfg(levels), Position("005930", {}), price=970,
               reentry_pullback_pct=3.0, last_exit_price=1000)
    assert len(d) == 1 and d[0].action == Action.BUY and d[0].level == 1


def test_reentry_immediate_when_no_exit_history():
    """청산 이력 없음(last_exit None): pullback 설정돼도 즉시 진입(참조 없음)."""
    levels = {1: LevelConfig(1, 5.0, 6.0, 100000)}
    d = decide(cfg(levels), Position("005930", {}), price=1000,
               reentry_pullback_pct=3.0, last_exit_price=None)
    assert len(d) == 1 and d[0].action == Action.BUY


# --- #6: buy trigger fires at the exact integer KRW (no float miss) ---

def test_buy_trigger_fires_at_exact_integer():
    # L1 avg 1000, L2 drop 7% -> trigger exactly 930원. price=930 이면 2차 매수돼야 함.
    levels = {1: LevelConfig(1, 5.0, 6.0, 100000), 2: LevelConfig(2, 7.0, 6.0, 100000)}
    pos = Position("005930", {1: hold(1, 1000)})
    decisions = decide(cfg(levels, buy=True, sell=False), pos, price=930)
    assert [(d.level, d.action) for d in decisions] == [(2, Action.BUY)]


# --- #7: sell target fires at the exact integer KRW (no float miss) ---

def test_sell_target_fires_at_exact_integer():
    # L1 avg 1075, profit 12% -> target exactly 1204원. price=1204 이면 매도돼야 함.
    levels = {1: LevelConfig(1, 5.0, 12.0, 100000)}
    pos = Position("005930", {1: hold(1, 1075)})
    decisions = decide(cfg(levels, buy=False, sell=True), pos, price=1204)
    assert [(d.level, d.action) for d in decisions] == [(1, Action.SELL)]
