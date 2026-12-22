import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialogButtonBox

from my_magic.engine.models import EntryMode, OrderType
from my_magic.store.db import connect
from my_magic.store.repository import Repository
from my_magic.ui.stock_dialog import StockDialog, new_stock_config
from my_magic.ui.window import MainWindow


def test_new_us_stock_normalizes_ticker_and_dollars():
    cfg = new_stock_config(" aapl ", "250.50", "USD")
    assert cfg.stock_code == "AAPL"
    assert cfg.entry_mode == EntryMode.AUTO
    assert cfg.buy_enabled and cfg.sell_enabled
    assert cfg.buy_order_type == cfg.sell_order_type == OrderType.LIMIT
    assert [(v.drop_pct, v.profit_pct, v.invest_amount) for v in cfg.levels.values()] == [
        (0.0, 4.0, 25050), (3.0, 2.0, 25050),
    ]


@pytest.mark.parametrize(("code", "amount", "currency"), [
    ("AAPL", "100", "KRW"), ("005930", "100", "USD"),
    ("005930", "1.50", "KRW"), ("005930", "0", "KRW"),
    ("AAPL", "1.002", "USD"), ("AAPL", "-1", "USD"),
])
def test_invalid_entries_are_rejected(code, amount, currency):
    with pytest.raises(ValueError):
        new_stock_config(code, amount, currency)


def test_insert_only_preserves_existing_stock_across_connections(tmp_path):
    db = tmp_path / "stocks.db"
    with connect(db) as first, connect(db) as second:
        repo = Repository(first)
        repo.save_stock_config(new_stock_config("005930", "300,000", "KRW"))
        with pytest.raises(ValueError, match="이미"):
            Repository(second).save_stock_config(
                new_stock_config("005930", "900000", "KRW"), insert_only=True
            )
        assert repo.load_stock_config("005930").levels[1].invest_amount == 300000


def test_add_first_stock_from_empty_window(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    with connect(tmp_path / "first.db") as conn:
        repo = Repository(conn)
        window = MainWindow(repo, currency="KRW")
        try:
            assert window.balance_model.rowCount() == 0
            result = []

            def submit():
                dialog = app.activeModalWidget()
                if not isinstance(dialog, StockDialog):
                    result.append(False)
                    return
                dialog.code.setText("005930")
                dialog.amount.setText("300000")
                dialog.buttons.button(QDialogButtonBox.StandardButton.Save).click()
                result.append(not dialog.isVisible())
                if dialog.isVisible():
                    dialog.reject()

            QTimer.singleShot(0, submit)
            window.btn_add_stock.click()
            assert result == [True]
            assert window.balance_model.rowCount() == 1
            cfg = repo.load_stock_config("005930")
            assert cfg.buy_enabled and cfg.sell_enabled
            assert window.chk_dry.isChecked()
            assert window.btn_start.isEnabled()
        finally:
            window.close()
