"""설정 검증: 차수별 개별 수익률이 '구멍' 위험을 만드는지 경고."""
from __future__ import annotations

from ..engine.models import StockConfig


def monotonic_sell_target_warnings(config: StockConfig) -> list[str]:
    """매도 타깃이 차수 순서대로 단조 비증가가 아니면 경고 목록 반환.

    예상 매수가(누적 하락)와 차수별 수익률로 예상 매도 타깃을 계산해,
    깊은 차수의 타깃이 얕은 차수보다 높으면(=얕은 차수가 먼저 매도되어
    중간 구멍 발생 가능) 해당 차수를 경고한다. 절대 기준가와 무관(비율).
    """
    warnings: list[str] = []
    cum_buy = 1.0
    prev_target = None
    for lvl in range(1, config.max_levels + 1):
        lc = config.levels[lvl]
        if lvl >= 2:
            cum_buy *= (1 - lc.drop_pct / 100)
        target = cum_buy * (1 + lc.profit_pct / 100)
        if prev_target is not None and target > prev_target:
            warnings.append(
                f"{lvl}차 매도 타깃이 {lvl - 1}차보다 높습니다 "
                f"(얕은 차수가 먼저 매도되어 중간 구멍 발생 가능). "
                f"보통 깊은 차수일수록 수익률을 같거나 작게 설정하세요."
            )
        prev_target = target
    return warnings
