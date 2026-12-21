"""Qt 테이블 모델 (얇은 래퍼)."""
from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, Qt
from PySide6.QtGui import QBrush, QColor

from ..broker.money import fmt_money
from .viewmodel import BalanceRow, SummaryRow, TradeRow

_HEADERS = ["종목", "최대차수", "보유차수", "보유수량", "매입금액", "실현손익"]

# 손익 색상(한국식): 상승/수익=빨강, 하락/손실=파랑
_BLUE = QColor(30, 90, 210)
_RED = QColor(210, 45, 45)


def _pnl_brush(value):
    """양수→빨강, 음수→파랑, 그 외(0/None)→기본색(None). 한국 증시 관례."""
    if value is None or value == 0:
        return None
    return QBrush(_RED if value > 0 else _BLUE)


def _fmt_pct(value):
    return "" if value is None else f"{value:+.2f}"


def _fmt_int(value):
    return "" if value is None else f"{value:,}"


class SummaryTableModel(QAbstractTableModel):
    def __init__(self, rows: list[SummaryRow] | None = None):
        super().__init__()
        self._rows: list[SummaryRow] = list(rows or [])

    def set_rows(self, rows: list[SummaryRow]) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def rowCount(self, parent=None) -> int:
        return len(self._rows)

    def columnCount(self, parent=None) -> int:
        return len(_HEADERS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return _HEADERS[section]
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or role != Qt.DisplayRole:
            return None
        r = self._rows[index.row()]
        return [
            r.stock_code,
            str(r.max_levels),
            str(r.holding_count),
            f"{r.total_qty:,}",
            fmt_money(r.total_cost),
            fmt_money(r.realized_pnl),
        ][index.column()]


class BalanceTableModel(QAbstractTableModel):
    """실시간 잔고 + 차수별 수익률."""

    _FIXED = ["종목", "종목명", "등락", "보유수량", "평균매입가", "현재가",
              "평가손익", "수익률(%)", "매입금액", "평가금액", "매매"]

    def __init__(self, rows: list[BalanceRow] | None = None, max_levels: int = 10):
        super().__init__()
        self._rows: list[BalanceRow] = list(rows or [])
        self._max_levels = max_levels
        self._headers = self._FIXED + [f"{i}차" for i in range(1, max_levels + 1)]

    def set_rows(self, rows: list[BalanceRow]) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def rowCount(self, parent=None) -> int:
        return len(self._rows)

    def columnCount(self, parent=None) -> int:
        return len(self._headers)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self._headers[section]
        return None

    def _cell(self, r: BalanceRow, col: int):
        """(표시문자열, 색상판정값) 반환. 색상값 None이면 기본색."""
        n = len(self._FIXED)
        if col >= n:                     # 차수 컬럼
            v = r.level_pcts[col - n]
            return _fmt_pct(v), v
        return [
            (r.stock_code, None),
            (r.name, None),
            (_fmt_pct(r.change_pct), r.change_pct),
            (_fmt_int(r.total_qty), None),
            (fmt_money(r.avg_buy_price) if r.total_qty else "", None),
            (fmt_money(r.current_price), None),
            (fmt_money(r.eval_pnl), r.eval_pnl),
            (_fmt_pct(r.profit_pct), r.profit_pct),
            (fmt_money(r.total_cost) if r.total_cost else "", None),
            (fmt_money(r.eval_amount), None),
            (r.mode, None),                  # 매매방식(자동/수동)
        ][col]

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        r = self._rows[index.row()]
        text, colorval = self._cell(r, index.column())
        if role == Qt.DisplayRole:
            return text
        if role == Qt.ForegroundRole:
            return _pnl_brush(colorval)
        return None


class HistoryTableModel(QAbstractTableModel):
    """매매내역(실현/매도)."""

    _HEADERS = ["차수", "날짜", "종목", "종목명", "수량", "매입단가", "매도단가",
                "평가손익", "수익률(%)"]

    def __init__(self, rows: list[TradeRow] | None = None):
        super().__init__()
        self._rows: list[TradeRow] = list(rows or [])

    def set_rows(self, rows: list[TradeRow]) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def rowCount(self, parent=None) -> int:
        return len(self._rows)

    def columnCount(self, parent=None) -> int:
        return len(self._HEADERS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self._HEADERS[section]
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        r = self._rows[index.row()]
        col = index.column()
        if role == Qt.DisplayRole:
            return [
                f"{r.level}차",
                r.traded_at.strftime("%Y-%m-%d"),
                r.stock_code,
                r.name,
                f"{r.qty:,}",
                fmt_money(r.buy_price),
                fmt_money(r.sell_price),
                fmt_money(r.profit_money),
                _fmt_pct(r.profit_pct),
            ][col]
        if role == Qt.ForegroundRole and col in (7, 8):
            return _pnl_brush(r.profit_money if col == 7 else r.profit_pct)
        return None
