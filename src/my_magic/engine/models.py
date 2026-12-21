from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class EntryMode(str, Enum):
    AUTO = "AUTO"
    MANUAL = "MANUAL"


class OrderType(str, Enum):
    LIMIT = "LIMIT"
    MARKET = "MARKET"


class TrancheStatus(str, Enum):
    PENDING = "PENDING"
    HOLDING = "HOLDING"


class Action(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


@dataclass(frozen=True)
class LevelConfig:
    level: int
    drop_pct: float       # 양수 크기. 직전 차수가 대비 이만큼 하락 시 매수
    profit_pct: float     # 양수. 해당 차수 매수가 대비 이만큼 상승 시 매도
    invest_amount: int    # 차수당 투자금(원)


@dataclass(frozen=True)
class ProfitBooster:
    enabled: bool
    trigger_pct: float    # 음수 저장(기본 -10.0)
    amount: int           # 원
    order_type: OrderType
    window_days: int


# 분할매매 최대 차수 상한(안전장치). 설정/임포트가 이 값을 넘지 못한다.
MAX_TRANCHE_CAP = 10


@dataclass(frozen=True)
class StockConfig:
    stock_code: str
    max_levels: int
    entry_mode: EntryMode
    buy_enabled: bool
    sell_enabled: bool
    buy_order_type: OrderType
    sell_order_type: OrderType
    levels: dict[int, LevelConfig]  # 1..max_levels
    profit_booster: "ProfitBooster | None" = None


@dataclass
class Tranche:
    level: int
    status: TrancheStatus
    qty: int = 0
    avg_buy_price: int = 0
    buy_date: datetime | None = None
    buy_key: str | None = None   # 매직스플릿 tr_buykey(추적/멱등용); 엔진 로직은 무시


@dataclass
class Position:
    stock_code: str
    tranches: dict[int, "Tranche"] = field(default_factory=dict)

    def holding_levels(self) -> list[int]:
        return sorted(
            lvl for lvl, t in self.tranches.items()
            if t.status == TrancheStatus.HOLDING
        )

    def deepest_holding(self) -> int | None:
        levels = self.holding_levels()
        return levels[-1] if levels else None


@dataclass(frozen=True)
class Decision:
    action: Action
    level: int
    qty: int
    price: int
    order_type: OrderType


@dataclass(frozen=True)
class RealizedTrade:
    stock_code: str
    level: int
    side: str             # "BUY" | "SELL"
    qty: int
    price: int
    amount: int           # 거래금액(원)
    profit_money: int     # 실현 수익금(원)
    profit_pct: float
    traded_at: datetime
    buy_key: str
