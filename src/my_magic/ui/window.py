"""메인 윈도우 — MDI 대시보드(실시간 잔고 + 매매내역) + 제어 툴바."""
from __future__ import annotations

import logging

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMdiArea,
    QPushButton, QTableView, QVBoxLayout, QWidget,
)

from ..broker.money import fmt_amount, fmt_money, parse_money
from ..store.repository import Repository
from .logpanel import LogPanel
from .models import BalanceTableModel, HistoryTableModel
from .viewmodel import build_balance_rows, build_trade_rows

log = logging.getLogger("my_magic.ui")

_MIN_LEVELS = 10       # 차수 컬럼 최소 개수(원본과 동일한 1~10차 기본 표시)
_ALL = "전체"

# 계좌 요약 항목: (account 키, 표시 제목, 종류). 종류=won|pnl|pct.
_SUMMARY = [
    ("deposit", "예수금", "won"),
    ("deposit_d2", "예수금 D+2", "won"),
    ("total_buy", "총매입금액", "won"),
    ("total_eval", "총평가금액", "won"),
    ("total_pnl", "총평가손익", "pnl"),
    ("pnl_pct", "수익률(%)", "pct"),
    ("est_asset", "추정자산", "won"),
]


def _pnl_color(v) -> str:
    """국내 관례: 이익=빨강, 손실=파랑, 0=회색."""
    if v > 0:
        return "#c62828"
    if v < 0:
        return "#1565c0"
    return "#666"

# 상태 표시등 색상 (배경, 글자)
_STATUS_STYLES = {
    "wait": ("대기 중", "#e8e8e8", "#333"),
    "run": ("● 실행 중", "#1e8e3e", "white"),
    "stop": ("정지됨", "#f0ad4e", "white"),
    "kill": ("■ KILL", "#d22d2d", "white"),
}


def _year_month(ts) -> str:
    """traded_at(문자열 ISO 또는 datetime) → 'YYYY-MM'."""
    return ts[:7] if isinstance(ts, str) else ts.strftime("%Y-%m")


class MainWindow(QMainWindow):
    def __init__(self, repo: Repository, *, is_mock: bool = True, controller=None,
                 currency: str = "KRW"):
        super().__init__()
        self.repo = repo
        self.controller = controller
        self._is_mock = is_mock
        self._currency = currency
        self.setWindowTitle("my_magic — 분할매매" + ("  [모의]" if is_mock else "  [실계좌]"))
        self.resize(1480, 820)

        # --- 제어 툴바 ---
        self.btn_start = QPushButton("시작")
        self.btn_stop = QPushButton("정지")
        self.chk_kill = QCheckBox("Kill switch")
        self.chk_dry = QCheckBox("Dry-run")
        self.chk_dry.setChecked(True)
        self.status = QLabel()
        self.status.setMinimumWidth(96)
        self.btn_stop.setEnabled(False)   # 시작 전엔 정지 비활성
        self.btn_start.clicked.connect(self._on_start)
        self.btn_stop.clicked.connect(self._on_stop)
        self.chk_kill.toggled.connect(self._on_kill)
        self.chk_dry.toggled.connect(self._on_dry)

        self.btn_strategy = QPushButton("매매전략")   # 차수별 전략 보기/편집 팝업
        self.btn_strategy.clicked.connect(self._on_strategy)
        self.btn_add_stock = QPushButton("종목 추가")
        self.btn_add_stock.clicked.connect(self._on_add_stock)

        # 전역 매수금액(종목·차수 공통). 설정 시 종목별 invest_amount 대신 사용.
        self.edit_buy_amount = QLineEdit()
        self.edit_buy_amount.setMaximumWidth(120)
        self.edit_buy_amount.setPlaceholderText("종목별 설정")
        # 전역값이 있으면 그 값, 없으면 현재 config의 공통(최빈) 매수금액을 표시.
        # 저장/엔진 단위(국내=원, 미국=센트)를 표시통화로 변환해 보여준다(미국=$).
        _cur_amt = self.repo.get_buy_amount()
        if _cur_amt is None:
            _cur_amt = self._common_invest_amount()
        if _cur_amt:
            self.edit_buy_amount.setText(fmt_amount(_cur_amt))
        self.edit_buy_amount.editingFinished.connect(self._on_buy_amount_changed)

        controls = QHBoxLayout()
        controls.addWidget(self.btn_start)
        controls.addWidget(self.btn_stop)
        controls.addWidget(QLabel(" 상태:"))
        controls.addWidget(self.status)          # 버튼 바로 옆(항상 보이게)
        controls.addSpacing(24)
        controls.addWidget(self.chk_kill)
        controls.addWidget(self.chk_dry)
        controls.addSpacing(24)
        controls.addWidget(QLabel("매수금액:"))
        controls.addWidget(self.edit_buy_amount)
        controls.addSpacing(24)
        controls.addWidget(self.btn_add_stock)
        controls.addWidget(self.btn_strategy)
        controls.addStretch(1)
        self._set_status("wait")

        # 계좌 요약 바(예수금·D+2·총매입·총평가·평가손익·수익률·추정자산)
        summary = self._build_summary_bar()

        # 차수 컬럼 수: 종목 설정의 최대 max_levels(최소 10). 11차+ 보유 누락 방지.
        cfg_levels = [self.repo.load_stock_config(c).max_levels
                      for c in self.repo.load_all_stock_codes()]
        self._max_levels = max(cfg_levels + [_MIN_LEVELS])
        self._history_sig: int | None = None   # 매매내역 변경 감지(건수)
        self._history_names_sig: int = -1       # 종목명 로딩 감지(프라임 후 재빌드)

        # --- MDI 영역 ---
        self.mdi = QMdiArea()
        self.balance_model = BalanceTableModel([], max_levels=self._max_levels)
        self.history_model = HistoryTableModel([])
        self._balance_sub = self._build_balance_subwindow()
        self._history_sub = self._build_history_subwindow()
        self._log_sub = self._build_log_subwindow()
        # 초기 배치: 잔고(상단 전체) / 하단 좌=매매내역, 우=로그
        self._balance_sub.setGeometry(4, 4, 1456, 380)
        self._history_sub.setGeometry(4, 388, 720, 384)
        self._log_sub.setGeometry(728, 388, 732, 384)

        layout = QVBoxLayout()
        layout.addLayout(controls)
        layout.addLayout(summary)
        layout.addWidget(self.mdi)
        central = QWidget()
        central.setLayout(layout)
        self.setCentralWidget(central)

        # 앱 오픈 시 WS 피드 시작(시세 상시 수신). 매매 실행은 '시작' 버튼(active).
        if self.controller:
            self.controller.start()
            # 자동 시작(AUTO_START): 드라이런 해제(실주문 게이트 열린 경우만)+시작 버튼을
            # 사람 대신 자동 수행. 게이트 잠금 시 Dry 유지한 채 시작(판단만, 실주문 없음).
            if getattr(self.controller, "auto_start", False):
                if self.controller.live_orders_allowed():
                    self.chk_dry.setChecked(False)   # → _on_dry → set_dry_run(False)
                self._on_start()                     # 매매 활성(active=True)
                log.info("자동 시작(AUTO_START): dry_run=%s, active=True",
                         self.chk_dry.isChecked())

        self.refresh()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.start(1000)

    def _build_summary_bar(self):
        """계좌 요약 바(제목 위 / 값 아래, 항목별 세로 스택). 값은 refresh 로 갱신."""
        bar = QHBoxLayout()
        bar.setSpacing(20)
        self._sum_labels: dict[str, tuple] = {}
        for key, title, kind in _SUMMARY:
            box = QVBoxLayout()
            box.setSpacing(1)
            t = QLabel(title)
            t.setStyleSheet("color:#888; font-size:11px;")
            v = QLabel("—")
            v.setStyleSheet("font-weight:bold; font-size:14px;")
            box.addWidget(t)
            box.addWidget(v)
            bar.addLayout(box)
            self._sum_labels[key] = (v, kind)
        bar.addStretch(1)
        return bar

    def _refresh_summary(self) -> None:
        """계좌 요약 값 갱신 — 컨트롤러가 브로커에서 조회해 둔 account(없으면 —)."""
        acct = getattr(self.controller, "account", None) if self.controller else None
        for key, (lbl, kind) in self._sum_labels.items():
            val = acct.get(key) if acct else None
            if val is None:
                lbl.setText("—")
                lbl.setStyleSheet("font-weight:bold; font-size:14px;")
                continue
            if kind == "pct":
                lbl.setText(f"{val:.2f}%")
                lbl.setStyleSheet(
                    f"font-weight:bold; font-size:14px; color:{_pnl_color(val)};")
            elif kind == "pnl":
                sign = "-" if val < 0 else ""
                lbl.setText(f"{sign}{fmt_money(abs(val))}")
                lbl.setStyleSheet(
                    f"font-weight:bold; font-size:14px; color:{_pnl_color(val)};")
            else:  # won
                color = "#2e7d32" if key in ("deposit", "deposit_d2") else "#333"
                text = fmt_money(val) or "0"
                # 예수금은 추정자산 대비 비중(%)도 함께 표시(현금 여력 한눈에).
                if key == "deposit" and acct and acct.get("est_asset"):
                    text += f"  ({val / acct['est_asset'] * 100:.0f}%)"
                lbl.setText(text)
                lbl.setStyleSheet(f"font-weight:bold; font-size:14px; color:{color};")

    def _common_invest_amount(self) -> int:
        """종목 config의 invest_amount 최빈값(전역 매수금액 기본 표시용).

        전역 매수금액 미설정 시, 현재 종목별 설정의 대표 금액을 채워
        입력칸이 비어 보이지 않게 한다(사용자가 바로 보고 수정 가능).
        """
        from collections import Counter
        amounts: list[int] = []
        for c in self.repo.load_all_stock_codes():
            cfg = self.repo.load_stock_config(c)
            amounts += [lc.invest_amount for lc in cfg.levels.values()]
        return Counter(amounts).most_common(1)[0][0] if amounts else 0

    # --- 서브창 구성 ---
    def _add_subwindow(self, widget: QWidget, title: str):
        sub = self.mdi.addSubWindow(widget)
        sub.setWindowTitle(title)
        sub.show()
        return sub

    def _build_balance_subwindow(self):
        view = QTableView()
        view.setModel(self.balance_model)
        view.setColumnHidden(0, True)   # 종목코드 숨김(종목명만 표시)
        view.setAlternatingRowColors(True)
        view.verticalHeader().setVisible(False)
        view.clicked.connect(self._on_balance_clicked)   # 매매 셀 클릭 → 자동/수동 토글
        self.balance_view = view
        hdr = view.horizontalHeader()
        # 고정 컬럼 폭(종목/종목명은 넓게, 나머지는 콤팩트)
        fixed_widths = [64, 130, 58, 68, 84, 78, 88, 70, 92, 92, 50]
        for i, w in enumerate(fixed_widths):
            view.setColumnWidth(i, w)
        # 차수 컬럼은 좁게(작은 % 숫자) → 더 많이 보이게
        for i in range(len(fixed_widths), self.balance_model.columnCount()):
            view.setColumnWidth(i, 52)
        hdr.setStretchLastSection(False)
        return self._add_subwindow(view, "실시간 잔고 (차수별 수익률)")

    def _build_history_subwindow(self):
        container = QWidget()
        vbox = QVBoxLayout(container)
        bar = QHBoxLayout()
        self.cmb_code = QComboBox()
        self.cmb_month = QComboBox()
        bar.addWidget(QLabel("종목"))
        bar.addWidget(self.cmb_code)
        bar.addWidget(QLabel("월"))
        bar.addWidget(self.cmb_month)
        bar.addStretch(1)
        view = QTableView()
        view.setModel(self.history_model)
        view.setColumnHidden(2, True)   # 종목코드 숨김(종목명만 표시)
        view.setAlternatingRowColors(True)
        view.verticalHeader().setVisible(False)
        vbox.addLayout(bar)
        vbox.addWidget(view)
        self._refresh_history_filters()
        self.cmb_code.currentIndexChanged.connect(self.refresh_history)
        self.cmb_month.currentIndexChanged.connect(self.refresh_history)
        return self._add_subwindow(container, "매매내역")

    def _build_log_subwindow(self):
        self.log_panel = LogPanel()
        self.log_panel.attach_to("my_magic")   # 모든 my_magic.* 로그를 실시간 표시
        return self._add_subwindow(self.log_panel, "자동매매 로그")

    @staticmethod
    def _rebuild_combo(combo: QComboBox, items: list[tuple[str, object]]) -> None:
        """현재 선택(currentData)을 보존하며 콤보 항목을 교체. 신호는 억제."""
        current = combo.currentData()
        combo.blockSignals(True)
        combo.clear()
        idx = 0
        for i, (label, data) in enumerate(items):
            combo.addItem(label, data)
            if data == current:
                idx = i
        combo.setCurrentIndex(idx)
        combo.blockSignals(False)

    def _refresh_history_filters(self) -> None:
        """종목/월 필터 항목을 데이터에서 재구성(선택 보존, 신호 억제)."""
        codes = [(_ALL, None)] + [(c, c) for c in self.repo.load_all_stock_codes()]
        months = sorted({_year_month(r["traded_at"]) for r in self.repo.realized_rows()
                         if r.get("traded_at")}, reverse=True)
        month_items = [(_ALL, None)] + [(ym, ym) for ym in months]
        self._rebuild_combo(self.cmb_code, codes)
        self._rebuild_combo(self.cmb_month, month_items)

    # --- 갱신 ---
    def _prices(self) -> dict[str, int]:
        if self.controller and getattr(self.controller, "prices", None):
            return self.controller.prices.snapshot()
        return {}

    def _meta(self) -> tuple[dict[str, str], dict[str, int]]:
        """(종목명, 기준가) 캐시. 컨트롤러가 없으면 빈 dict."""
        if self.controller:
            return (getattr(self.controller, "names", {}) or {},
                    getattr(self.controller, "bases", {}) or {})
        return {}, {}

    def refresh(self) -> None:
        codes = self.repo.load_all_stock_codes()
        configs = {c: self.repo.load_stock_config(c) for c in codes}
        positions = {c: self.repo.load_position(c) for c in codes}
        names, bases = self._meta()
        self.balance_model.set_rows(
            build_balance_rows(configs, positions, self._prices(), self._max_levels,
                               names=names, base_prices=bases))
        self._maybe_refresh_history()
        self._refresh_summary()
        if self.controller is not None:
            self.controller.check_feed_watchdog()   # 피드 정지 감시(정지 진입 시 경고 로그)
            write_status = getattr(self.controller, "maybe_write_status", None)
            if write_status:
                write_status()                          # 폰 상태 웹용 상태 파일(30초마다)

    def _maybe_refresh_history(self) -> None:
        """매매내역은 매도 건수 또는 종목명 로딩이 바뀔 때만 재빌드(불필요한 리셋 방지).

        종목명은 시작 직후 백그라운드 프라임으로 채워지므로, 그 전에 그려지면 빈칸이
        된다. 종목명 개수(nsig)가 바뀌면 한 번 더 재빌드해 종목명을 채운다.
        """
        cnt = self.repo.realized_count()
        names, _ = self._meta()
        nsig = len(names)
        if cnt == self._history_sig and nsig == self._history_names_sig:
            return
        self._history_sig = cnt
        self._history_names_sig = nsig
        self._refresh_history_filters()   # 새 달/종목이 생기면 필터에 반영
        self.refresh_history()

    def refresh_history(self) -> None:
        code = self.cmb_code.currentData()
        ym = self.cmb_month.currentData()
        year = month = None
        if ym:
            year, month = int(ym[:4]), int(ym[5:7])
        names, _ = self._meta()
        rows = build_trade_rows(self.repo.realized_rows(),
                                year=year, month=month, code=code, names=names)
        self.history_model.set_rows(rows)

    # --- 상태 표시등 ---
    def _set_status(self, key: str) -> None:
        text, bg, fg = _STATUS_STYLES[key]
        self.status.setText(text)
        self.status.setStyleSheet(
            f"background:{bg}; color:{fg}; padding:3px 10px; border-radius:4px;"
            f"font-weight:bold;")

    # --- 제어 (controller가 있을 때 위임) ---
    def _on_start(self):
        if self.controller:
            self.controller.set_active(True)
        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self._set_status("kill" if self.chk_kill.isChecked() else "run")
        acct = "모의계좌" if self._is_mock else "실계좌"
        mode = "Dry-run(미주문)" if self.chk_dry.isChecked() else f"실주문({acct})"
        log.info("▶ 매매 시작 — active=True, %s", mode)

    def _on_stop(self):
        if self.controller:
            self.controller.set_active(False)
        self.btn_start.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self._set_status("stop")
        log.info("■ 매매 정지 — active=False (시세 수신은 계속)")

    def _on_kill(self, checked):
        if self.controller:
            self.controller.set_kill(checked)
        if checked:
            self._set_status("kill")
        else:
            self._set_status("run" if not self.btn_start.isEnabled() else "wait")
        log.info("Kill switch %s", "ON — 모든 주문 차단" if checked else "OFF")

    def _on_buy_amount_changed(self):
        """전역 매수금액 입력 → 스토어 저장(빈값이면 종목별 config 사용).

        표시통화(국내=원, 미국=달러)로 입력받아 저장/엔진 단위(원/센트)로 변환한다.
        예: 미국 앱에서 '5000' 또는 '$5,000' → 500000센트($5,000) 저장.
        """
        txt = self.edit_buy_amount.text().strip()
        amount = parse_money(txt)   # 표시통화 → 저장 단위(원/센트). 빈값이면 None
        if amount is None:
            self.repo.set_setting("buy_amount", "")
            log.info("전역 매수금액 해제 — 종목별 설정 사용")
            return
        if amount > 0:
            self.repo.set_buy_amount(amount)
            self.edit_buy_amount.setText(fmt_amount(amount))
            log.info("전역 매수금액 설정: %s", fmt_money(amount))

    def _on_add_stock(self):
        from .stock_dialog import StockDialog

        if StockDialog(self.repo, self._currency, self).exec():
            self._history_sig = None
            self.refresh()

    def _on_strategy(self):
        """매매전략 팝업(차수별 하락%/수익%/금액 보기·편집, 전역+종목별)."""
        from .strategy_dialog import StrategyDialog
        names = {}
        try:
            names = self.repo.get_stock_names()
        except Exception:
            pass
        StrategyDialog(self.repo, names, self).exec()
        self.refresh()   # 저장분 반영

    def _on_balance_clicked(self, index):
        """잔고 표의 '매매' 컬럼 클릭 → 종목별 자동↔수동 전환(스토어 저장)."""
        if index.column() != len(BalanceTableModel._FIXED) - 1:   # 매매 컬럼
            return
        rows = self.balance_model._rows
        if index.row() >= len(rows):
            return
        r = rows[index.row()]
        if r.mode == "청산":
            # 청산(매수OFF) 종목은 토글 대상이 아니다 — 오클릭으로 매수가 재개되면
            # 분할청산 래더가 되사기 시작한다(실계좌 사고 방지).
            log.info("[%s] 청산 모드 — 매매방식 전환 안 함(매수OFF 유지)", r.stock_code)
            return
        new_mode = "MANUAL" if r.mode == "자동" else "AUTO"
        self.repo.set_entry_mode(r.stock_code, new_mode)
        log.info("[%s] 매매방식 → %s", r.stock_code,
                 "수동" if new_mode == "MANUAL" else "자동")
        self.refresh()

    def _on_dry(self, checked):
        if self.controller:
            self.controller.set_dry_run(checked)
        log.info("Dry-run %s", "ON — 판단만(미주문)" if checked
                 else ("OFF — 모의계좌 주문 전송" if self._is_mock
                       else "OFF — ⚠️실계좌 실주문 전송"))
