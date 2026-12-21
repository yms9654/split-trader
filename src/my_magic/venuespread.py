"""거래소 간 호가 괴리(KRX vs NXT) 계산. SOR 라우팅의 실익 판단용.

SOR(최선주문집행)은 두 거래소 중 유리한 쪽으로 주문을 보낸다. 그 실익은 두 거래소의
가격이 얼마나 벌어지느냐에 달려 있다 — 붙어 있으면 라우팅 품질은 쟁점이 아니다.
실제 체결이 필요한 '라우팅 검증' 대신, 실주문 없이 답할 수 있게 바꾼 지표다.
"""
from __future__ import annotations


def spread_bps(krx_price: int, nxt_price: int) -> float | None:
    """(NXT − KRX) / KRX 를 bp(만분율)로. 한쪽이라도 값이 없으면 None.

    부호는 방향을 남긴다: 음수면 NXT 가 싸다(매수자에게 유리).
    NXT 미상장 종목은 조회가 0 이므로 None 이 되어 집계에서 빠진다.
    """
    if krx_price <= 0 or nxt_price <= 0:
        return None
    return round((nxt_price - krx_price) / krx_price * 10_000, 4)
