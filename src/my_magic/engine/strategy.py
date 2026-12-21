from __future__ import annotations

from .models import Action, Decision, EntryMode, Position, StockConfig


def _sell_decisions(config: StockConfig, position: Position, price: int) -> list[Decision]:
    out: list[Decision] = []
    if not config.sell_enabled:
        return out
    for level in position.holding_levels():
        t = position.tranches[level]
        lc = config.levels[level]
        target = round(t.avg_buy_price * (1 + lc.profit_pct / 100))
        if price >= target:
            out.append(Decision(Action.SELL, level, t.qty, price, config.sell_order_type))
    return out


def _buy_decisions(config: StockConfig, position: Position, price: int,
                   buy_amount: int | None = None,
                   reentry_pullback_pct: float = 0.0,
                   last_exit_price: int | None = None) -> list[Decision]:
    if not config.buy_enabled:
        return []
    # 전역 매수금액이 주어지면 종목별 차수 invest_amount 대신 그 공통 금액 사용.
    def _amt(lc):
        return buy_amount if buy_amount is not None else lc.invest_amount
    deepest = position.deepest_holding()
    if deepest is None:
        if config.entry_mode != EntryMode.AUTO:
            return []
        # 눌림목 재진입: 마지막 청산가 대비 pullback% 이상 눌린 뒤에만 1차 재진입.
        # (pullback 0 이거나 청산 이력 없으면 종전처럼 현재가에 즉시 재진입)
        if reentry_pullback_pct > 0 and last_exit_price:
            if price > round(last_exit_price * (1 - reentry_pullback_pct / 100)):
                return []
        lc = config.levels[1]
        qty = _amt(lc) // price
        if qty <= 0:
            return []
        return [Decision(Action.BUY, 1, qty, price, config.buy_order_type)]
    next_level = deepest + 1
    if next_level > config.max_levels:
        return []
    prev = position.tranches[deepest]
    lc = config.levels[next_level]
    trigger = round(prev.avg_buy_price * (1 - lc.drop_pct / 100))
    if price > trigger:
        return []
    qty = _amt(lc) // price
    if qty <= 0:
        return []
    return [Decision(Action.BUY, next_level, qty, price, config.buy_order_type)]


def decide(config: StockConfig, position: Position, price: int, *,
           buy_amount: int | None = None,
           reentry_pullback_pct: float = 0.0,
           last_exit_price: int | None = None) -> list[Decision]:
    """buy_amount: 전역 매수금액(원/센트). 지정 시 종목별 invest_amount 대신 사용.

    reentry_pullback_pct/last_exit_price: 완전 청산 후 눌림목 재진입 제어. pullback>0
    이고 청산가가 있으면, 마지막 청산가 대비 그 %만큼 눌렸을 때만 1차를 재진입한다.
    """
    decisions: list[Decision] = []
    if price <= 0:
        return decisions  # 0/음수 가격 tick은 무시(나눗셈 보호)
    decisions.extend(_sell_decisions(config, position, price))
    decisions.extend(_buy_decisions(config, position, price, buy_amount,
                                    reentry_pullback_pct, last_exit_price))
    return decisions
