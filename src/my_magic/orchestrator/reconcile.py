"""로컬 차수 상태 ↔ 브로커 잔고 정합성 점검.

브로커 잔고는 종목별 합산 수량만 알려주므로, 우리 차수별 상태의 합산 수량과
대조해 불일치(drift)를 경고한다. (브로커는 차수 개념이 없어 재구성은 불가)
"""
from __future__ import annotations

from ..engine.models import TrancheStatus


def check_drift(client, repo) -> list[str]:
    broker = {h.stock_code: h.qty for h in client.balance()}
    warnings: list[str] = []
    for code in repo.load_all_stock_codes():
        pos = repo.load_position(code)
        local_qty = sum(t.qty for t in pos.tranches.values()
                        if t.status == TrancheStatus.HOLDING)
        broker_qty = broker.get(code, 0)
        if local_qty != broker_qty:
            warnings.append(
                f"{code}: 로컬 보유 {local_qty}주 ≠ 브로커 {broker_qty}주 (정합성 불일치)"
            )
    return warnings
