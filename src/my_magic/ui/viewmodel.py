"""UI 표시용 행 빌더 (순수 함수, Qt 비의존)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from ..engine.models import Position, StockConfig, TrancheStatus

_KST = ZoneInfo("Asia/Seoul")   # 모든 표시 시간은 한국시간


@dataclass(frozen=True)
class PositionRow:
    stock_code: str
    level: int
    status: str
    qty: int
    avg_buy_price: int


@dataclass(frozen=True)
class SummaryRow:
    stock_code: str
    max_levels: int
    holding_count: int
    total_qty: int
    total_cost: int
    realized_pnl: int


def build_position_rows(configs: dict[str, StockConfig],
                        positions: dict[str, Position]) -> list[PositionRow]:
    rows: list[PositionRow] = []
    for code in sorted(configs):
        pos = positions.get(code)
        if not pos:
            continue
        for lvl in sorted(pos.tranches):
            t = pos.tranches[lvl]
            if t.status != TrancheStatus.HOLDING:
                continue
            rows.append(PositionRow(code, lvl, t.status.value, t.qty, t.avg_buy_price))
    return rows


def build_summary_rows(configs: dict[str, StockConfig],
                       positions: dict[str, Position],
                       realized_summary: dict[str, int]) -> list[SummaryRow]:
    rows: list[SummaryRow] = []
    for code in sorted(configs):
        cfg = configs[code]
        pos = positions.get(code) or Position(code, {})
        held = [t for t in pos.tranches.values() if t.status == TrancheStatus.HOLDING]
        rows.append(SummaryRow(
            stock_code=code,
            max_levels=cfg.max_levels,
            holding_count=len(held),
            total_qty=sum(t.qty for t in held),
            total_cost=sum(t.qty * t.avg_buy_price for t in held),
            realized_pnl=realized_summary.get(code, 0),
        ))
    return rows


# --- 실시간 잔고 (차수별 수익률 포함) ---

@dataclass(frozen=True)
class BalanceRow:
    stock_code: str
    name: str                       # 종목명 (없으면 "")
    total_qty: int
    avg_buy_price: int              # 수량가중 평균매입가 (보유 없으면 0)
    total_cost: int                 # 매입금액
    current_price: int | None       # 현재가 (미수신 시 None)
    change_pct: float | None        # 등락률 = 현재가/기준가 − 1 (기준가/현재가 없으면 None)
    eval_amount: int | None         # 평가금액 = 현재가 × 수량
    eval_pnl: int | None            # 평가손익 = 평가금액 − 매입금액
    profit_pct: float | None        # 수익률(%)
    level_pcts: tuple[float | None, ...]  # 1..max_levels 각 차수 수익률(미보유/미수신 None)
    mode: str = ""                  # 매매방식: "자동"(AUTO) / "수동"(MANUAL) / "청산"(매수OFF)


def build_balance_rows(configs: dict[str, StockConfig],
                       positions: dict[str, Position],
                       prices: dict[str, int],
                       max_levels: int = 10, *,
                       names: dict[str, str] | None = None,
                       base_prices: dict[str, int] | None = None) -> list[BalanceRow]:
    """종목별 실시간 잔고행. 현재가가 없으면 시세 의존 값은 None(0 오인 금지)."""
    names = names or {}
    base_prices = base_prices or {}
    rows: list[BalanceRow] = []
    for code in sorted(configs):
        pos = positions.get(code) or Position(code, {})
        held = {lvl: t for lvl, t in pos.tranches.items()
                if t.status == TrancheStatus.HOLDING}
        total_qty = sum(t.qty for t in held.values())
        total_cost = sum(t.qty * t.avg_buy_price for t in held.values())
        avg = round(total_cost / total_qty) if total_qty else 0
        price = prices.get(code)

        if price is not None and total_qty > 0 and total_cost > 0:
            eval_amount: int | None = price * total_qty
            eval_pnl: int | None = eval_amount - total_cost
            profit_pct: float | None = (eval_amount / total_cost - 1) * 100
        else:
            eval_amount = eval_pnl = profit_pct = None

        base = base_prices.get(code)
        change_pct = ((price / base - 1) * 100
                      if price is not None and base else None)

        level_pcts: list[float | None] = []
        for lvl in range(1, max_levels + 1):
            t = held.get(lvl)
            if t and price is not None and t.avg_buy_price > 0:
                level_pcts.append((price / t.avg_buy_price - 1) * 100)
            else:
                level_pcts.append(None)

        # 매수OFF = 팔기만 하는 상태 → '청산'(분할청산 래더 등 의도된 설정).
        # 진입방식(AUTO/MANUAL)보다 우선 표시하고, 클릭 토글도 막는다(window).
        cfg = configs[code]
        mode = ("청산" if not cfg.buy_enabled
                else "자동" if cfg.entry_mode.value == "AUTO" else "수동")
        rows.append(BalanceRow(
            stock_code=code, name=names.get(code, ""), total_qty=total_qty,
            avg_buy_price=avg, total_cost=total_cost, current_price=price,
            change_pct=change_pct, eval_amount=eval_amount, eval_pnl=eval_pnl,
            profit_pct=profit_pct, level_pcts=tuple(level_pcts), mode=mode,
        ))
    return rows


# --- 매매내역 (실현/매도) ---

@dataclass(frozen=True)
class TradeRow:
    level: int
    traded_at: datetime
    stock_code: str
    qty: int
    buy_price: int      # 매입단가 = 매도가 − 손익/수량 (수량 0이면 매도가)
    sell_price: int
    profit_money: int
    profit_pct: float
    name: str = ""      # 종목명 (없으면 "")


def build_trade_rows(raw: list[dict], *, year: int | None = None,
                     month: int | None = None, code: str | None = None,
                     names: dict[str, str] | None = None) -> list[TradeRow]:
    """realized_pnl 원시행 → TradeRow. 년/월/종목 필터, 날짜 내림차순 정렬."""
    rows: list[TradeRow] = []
    for r in raw:
        if code is not None and r["stock_code"] != code:
            continue
        ts = r["traded_at"]
        dt = ts if isinstance(ts, datetime) else datetime.fromisoformat(ts)
        # 모든 시간은 한국시간(KST). import(naive)와 실매매(aware)가 섞여도
        # 정렬/비교가 깨지지 않게 naive 는 KST 로 간주해 aware 로 통일한다.
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_KST)
        if year is not None and dt.year != year:
            continue
        if month is not None and dt.month != month:
            continue
        qty = r["qty"]
        sell_price = r["price"]
        profit = r["profit_money"]
        buy_price = round(sell_price - profit / qty) if qty else sell_price
        rows.append(TradeRow(
            level=r["level"], traded_at=dt, stock_code=r["stock_code"], qty=qty,
            buy_price=buy_price, sell_price=sell_price, profit_money=profit,
            profit_pct=r["profit_pct"], name=(names or {}).get(r["stock_code"], ""),
        ))
    rows.sort(key=lambda x: x.traded_at, reverse=True)
    return rows
