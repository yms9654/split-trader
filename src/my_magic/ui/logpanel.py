"""앱 내 실시간 로그 패널 (백그라운드 스레드 로그를 UI에 안전하게 표시)."""
from __future__ import annotations

import logging

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import (
    QCheckBox, QHBoxLayout, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

_FMT = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%H:%M:%S")


class _Emitter(QObject):
    message = Signal(str)


class QtLogHandler(logging.Handler):
    """logging 레코드를 Qt 시그널로 전달.

    WS/매매 스레드에서 발생한 로그를 UI 스레드로 안전하게 넘긴다
    (시그널이 스레드 경계를 넘으면 Qt가 자동으로 큐 연결 사용).
    """

    def __init__(self) -> None:
        super().__init__()
        self.emitter = _Emitter()
        self.setFormatter(_FMT)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
        except Exception:
            return
        self.emitter.message.emit(msg)


class LogPanel(QWidget):
    def __init__(self, max_lines: int = 3000):
        super().__init__()
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setMaximumBlockCount(max_lines)   # 오래된 줄 자동 폐기
        self.chk_autoscroll = QCheckBox("자동 스크롤")
        self.chk_autoscroll.setChecked(True)
        btn_clear = QPushButton("지우기")
        btn_clear.clicked.connect(self.view.clear)

        bar = QHBoxLayout()
        bar.addWidget(self.chk_autoscroll)
        bar.addStretch(1)
        bar.addWidget(btn_clear)
        lay = QVBoxLayout(self)
        lay.addLayout(bar)
        lay.addWidget(self.view)

        self.handler = QtLogHandler()
        self.handler.emitter.message.connect(self._append)

    def _append(self, msg: str) -> None:
        self.view.appendPlainText(msg)
        if self.chk_autoscroll.isChecked():
            sb = self.view.verticalScrollBar()
            sb.setValue(sb.maximum())

    def attach_to(self, logger_name: str = "my_magic",
                  level: int = logging.INFO) -> None:
        lg = logging.getLogger(logger_name)
        lg.setLevel(level)
        lg.addHandler(self.handler)
