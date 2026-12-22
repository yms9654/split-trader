"""Register a stock with the basic two-level strategy."""
from __future__ import annotations

import re
import sqlite3
from decimal import Decimal

from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit

from ..engine.models import EntryMode, LevelConfig, OrderType, StockConfig
from ..store.repository import Repository


def new_stock_config(code: str, amount: str, currency: str) -> StockConfig:
    code = code.strip().upper()
    if currency == "USD":
        if not re.fullmatch(r"[A-Z][A-Z0-9]{0,9}(?:[.-][A-Z0-9]{1,3})?", code):
            raise ValueError("미국 종목의 티커를 입력하세요. 예 AAPL")
        unit, scale, decimals = "달러", 100, r"(?:\.[0-9]{1,2})?"
    else:
        if not re.fullmatch(r"[A-Z0-9]{6}", code) or not code[0].isdigit():
            raise ValueError("국내 종목의 6자리 코드를 입력하세요. 예 005930")
        unit, scale, decimals = "원", 1, ""
    amount = amount.strip()
    if not re.fullmatch(r"(?:[0-9]{1,12}|[0-9]{1,3}(?:,[0-9]{3}){1,3})" + decimals, amount):
        raise ValueError(f"차수당 매수금액을 {unit} 단위로 입력하세요.")
    stored = int(Decimal(amount.replace(",", "")) * scale)
    if stored <= 0:
        raise ValueError("차수당 매수금액은 0보다 커야 합니다.")
    return StockConfig(
        stock_code=code, max_levels=2, entry_mode=EntryMode.AUTO,
        buy_enabled=True, sell_enabled=True,
        buy_order_type=OrderType.LIMIT, sell_order_type=OrderType.LIMIT,
        levels={1: LevelConfig(1, 0.0, 4.0, stored),
                2: LevelConfig(2, 3.0, 2.0, stored)},
    )


class StockDialog(QDialog):
    def __init__(self, repo: Repository, currency: str, parent=None):
        super().__init__(parent)
        self.repo = repo
        self.currency = currency
        us = currency == "USD"
        self.setWindowTitle("종목 추가 · 미국" if us else "종목 추가 · 국내")
        self.code = QLineEdit()
        self.code.setPlaceholderText("AAPL" if us else "005930")
        self.amount = QLineEdit()
        self.amount.setPlaceholderText("250.00" if us else "300,000")
        self.message = QLabel()
        self.message.setStyleSheet("color: #b3261e;")
        self.message.setWordWrap(True)
        self.message.hide()

        instructions = QLabel(
            "매수와 매도를 자동으로 설정합니다. 1차 익절 4%, 2차 진입 하락폭 3%, 2차 익절 2%입니다. "
            "전역 매수금액이 있으면 주문에는 그 금액이 적용됩니다. 이미 실주문 중이면 새 종목도 주문 대상이 될 수 있습니다."
        )
        instructions.setWordWrap(True)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.accepted.connect(self.save)
        self.buttons.rejected.connect(self.reject)
        form = QFormLayout(self)
        form.addRow("티커" if us else "종목코드", self.code)
        form.addRow("차수당 매수금액 (달러)" if us else "차수당 매수금액 (원)", self.amount)
        form.addRow(instructions)
        form.addRow(self.message)
        form.addRow(self.buttons)
        self.setMinimumWidth(420)

    def save(self) -> None:
        try:
            config = new_stock_config(self.code.text(), self.amount.text(), self.currency)
            self.repo.save_stock_config(config, insert_only=True)
        except ValueError as exc:
            self.message.setText(str(exc))
            self.message.show()
            return
        except sqlite3.Error:
            self.message.setText("종목을 저장하지 못했습니다. DB 파일과 쓰기 권한을 확인한 뒤 다시 시도하세요.")
            self.message.show()
            return
        self.accept()
