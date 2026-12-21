"""차수별 매매전략 보기/편집 다이얼로그 — 전역 + 종목별.

대상 드롭다운에서 [전역] 또는 종목을 고른다.
- [전역]: 전역 차수별 전략(하락%/수익%/금액)을 편집·저장. '전역 사용' 종목들이 이 값을 쓴다.
- 종목: '전역 전략 사용' 체크 시 전역값을 쓰고(표는 읽기전용), 해제 시 종목 자체 차수값을 편집.
금액은 표시통화(국내=원/미국=달러)로 입출력하고 저장 단위(원/센트)로 변환한다.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QHBoxLayout, QHeaderView,
    QLabel, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from ..broker.money import fmt_amount, parse_money

_GLOBAL = "__global__"

# 종목이 하나도 없는 신규 DB용 폴백 사다리(금액은 사용자가 채워야 하므로 0).
# 하락%는 차수가 오를수록 커진다 — 전 차수 평탄 2%는 고차수에서 조금만 빠져도
# 계속 추가매수해 과도한 물타기가 되므로 기본값으로 쓰면 안 된다.
# 2026-10-28 운용 간격과 맞춘다(깊은 차수 확대, 바닥 -35% → -47%). scripts/set_spacing.py.
_FALLBACK_DROPS = (2.0, 2.0, 2.0, 2.0, 4.0, 5.0, 8.0, 10.0, 12.0, 15.0)
_FALLBACK_LEVELS = {lv: (drop, 6.0 if lv == 1 else 2.0, 0)
                    for lv, drop in enumerate(_FALLBACK_DROPS, start=1)}


class StrategyDialog(QDialog):
    def __init__(self, repo, names: dict | None = None, parent=None):
        super().__init__(parent)
        self.repo = repo
        self.names = names or {}
        self.setWindowTitle("매매전략 (차수별)")
        self.resize(480, 500)

        self.cmb_target = QComboBox()
        self.cmb_target.addItem("[전역]", _GLOBAL)
        for code in repo.load_all_stock_codes():
            self.cmb_target.addItem(f"{code}  {self.names.get(code, '')}".strip(), code)

        self.chk_global = QCheckBox("전역 전략 사용")
        # 눌림목 재진입%(전역): 완전 청산 후 이 %만큼 눌려야 1차 재진입. 0=즉시 재진입.
        self.spn_reentry = QDoubleSpinBox()
        self.spn_reentry.setRange(0.0, 50.0)
        self.spn_reentry.setSingleStep(0.5)
        self.spn_reentry.setDecimals(1)
        self.spn_reentry.setSuffix(" %")
        self.spn_reentry.setValue(repo.get_reentry_pullback_pct())
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["차수", "하락%", "수익%", "금액"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)

        self.btn_save = QPushButton("저장")
        btn_close = QPushButton("닫기")

        top = QHBoxLayout()
        top.addWidget(QLabel("대상:"))
        top.addWidget(self.cmb_target, 1)
        top.addWidget(self.chk_global)
        top.addSpacing(16)
        top.addWidget(QLabel("눌림목 재진입:"))
        top.addWidget(self.spn_reentry)
        btns = QHBoxLayout()
        btns.addStretch(1)
        btns.addWidget(self.btn_save)
        btns.addWidget(btn_close)
        lay = QVBoxLayout()
        lay.addLayout(top)
        lay.addWidget(self.table)
        lay.addLayout(btns)
        self.setLayout(lay)

        self.cmb_target.currentIndexChanged.connect(self._on_target_changed)
        self.chk_global.toggled.connect(self._refill)   # 토글은 표만 갱신(체크 상태 유지)
        self.btn_save.clicked.connect(self._on_save)
        btn_close.clicked.connect(self.reject)
        self._on_target_changed()

    def _target(self):
        return self.cmb_target.currentData()

    def _default_levels(self):
        """전역 미설정 시 기본 템플릿 — 기존 종목 전략(최빈 사다리)과 동일하게.

        하드코딩 상수는 실제 설정과 어긋나 위험하다. 종목이 없을 때만 폴백을 쓴다.
        """
        return self.repo.common_stock_levels() or dict(_FALLBACK_LEVELS)

    def _on_target_changed(self):
        """대상 변경 시에만 체크박스를 repo 값으로 세팅(토글 자체는 건드리지 않음)."""
        target = self._target()
        is_global = target == _GLOBAL
        self.chk_global.setVisible(not is_global)
        if not is_global:
            self.chk_global.blockSignals(True)
            self.chk_global.setChecked(self.repo.uses_global_strategy(target))
            self.chk_global.blockSignals(False)
        self._refill()

    def _refill(self):
        target = self._target()
        if target == _GLOBAL:
            levels, editable = self.repo.get_global_strategy() or self._default_levels(), True
        elif self.chk_global.isChecked():   # 전역 사용 → 전역값 읽기전용
            levels, editable = self.repo.get_global_strategy() or self._default_levels(), False
        else:                                # 종목 자체값 편집
            levels, editable = self.repo.get_stock_levels(target) or self._default_levels(), True
        self._fill(levels, editable)

    def _fill(self, levels, editable):
        rows = sorted(levels.items())
        self.table.setRowCount(len(rows))
        for i, (lv, (dp, pp, am)) in enumerate(rows):
            for c, text in enumerate([str(lv), f"{dp:g}", f"{pp:g}", fmt_amount(am)]):
                item = QTableWidgetItem(text)
                if c == 0 or not editable:     # 차수 열 + 읽기전용 모드는 편집 불가
                    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                self.table.setItem(i, c, item)

    def _collect(self):
        out = {}
        for i in range(self.table.rowCount()):
            lv = int(self.table.item(i, 0).text())
            dp = float(self.table.item(i, 1).text())
            pp = float(self.table.item(i, 2).text())
            out[lv] = (dp, pp, parse_money(self.table.item(i, 3).text()) or 0)
        return out

    def save(self):
        """대상/체크 상태에 따라 저장. 테스트에서 직접 호출 가능."""
        # 눌림목 재진입%는 전역 설정 → 대상과 무관하게 항상 저장.
        self.repo.set_reentry_pullback_pct(self.spn_reentry.value())
        target = self._target()
        if target == _GLOBAL:
            self.repo.set_global_strategy(self._collect())
        else:
            use = self.chk_global.isChecked()
            self.repo.set_uses_global(target, use)
            if not use:
                self.repo.save_stock_levels(target, self._collect())

    def _on_save(self):
        try:
            self.save()
        except Exception as e:
            QMessageBox.warning(self, "저장 실패", f"입력값을 확인하세요.\n{e}")
            return
        QMessageBox.information(self, "저장됨", "매매전략을 저장했습니다.")
