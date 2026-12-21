"""주문 사양 — 거래소 라우팅(KRX/SOR/NXT) 주문유형과 KRX 호가단위. 순수 함수.

PyQt5/OCX 에 의존하지 않으므로 64bit 테스트 환경에서 그대로 검증된다.

2025년 넥스트레이드(NXT) 출범으로 같은 종목이 KRX·NXT 두 곳에서 거래된다.
koa_devguide.xml 이 SendOrder 주문유형을 아래처럼 확장했다:

    SOR(최선주문집행)  11:매수 12:매도 13:취소 15:정정   ※ 14 아님
    NXT(넥스트레이드)  21:매수 22:매도 23:취소 25:정정   ※ 24 아님
    KRX(기존)           1:매수  2:매도  3:매수취소 4:매도취소

SOR 은 증권사가 KRX/NXT 호가를 동시에 보고 유리한 쪽으로 자동 라우팅한다.
NXT 전용(21/22)은 NXT 미상장 종목에서 거부되므로 종목 목록 관리가 필요하다.
"""
from __future__ import annotations

VENUES = ("KRX", "SOR", "NXT")

_ORDER = {
    ("KRX", "BUY"): 1, ("KRX", "SELL"): 2,
    ("SOR", "BUY"): 11, ("SOR", "SELL"): 12,
    ("NXT", "BUY"): 21, ("NXT", "SELL"): 22,
}
# SOR/NXT 취소는 매수·매도 공통 단일코드. KRX 만 매수(3)/매도(4)가 나뉜다.
_CANCEL = {
    ("KRX", "BUY"): 3, ("KRX", "SELL"): 4,
    ("SOR", "BUY"): 13, ("SOR", "SELL"): 13,
    ("NXT", "BUY"): 23, ("NXT", "SELL"): 23,
}


def _key(side, venue) -> tuple[str, str]:
    v = str(venue or "KRX").strip().upper()
    s = str(side or "").strip().upper()
    if v not in VENUES:
        raise ValueError(f"알 수 없는 거래소 라우팅: {venue!r} (허용: {', '.join(VENUES)})")
    if s not in ("BUY", "SELL"):
        raise ValueError(f"알 수 없는 매매구분: {side!r} (허용: BUY, SELL)")
    return (v, s)


def order_type(side: str, venue: str = "KRX") -> int:
    """신규주문 SendOrder nOrderType. venue 기본 KRX(기존 동작 유지)."""
    return _ORDER[_key(side, venue)]


def cancel_type(side: str = "BUY", venue: str = "KRX") -> int:
    """취소주문 SendOrder nOrderType. venue 기본 KRX(기존 동작 유지)."""
    return _CANCEL[_key(side, venue)]


def resolve_cancel_venue(org_ord_no, status_fn, *, venues=("NXT", "KRX"),
                         default="NXT", nxt_listed=None) -> str:
    """원주문이 얹힌 거래소를 거래소별 조회로 판별한다. 못 찾으면 default.

    nxt_listed=False(NXT 미취급 종목)면 조회 없이 KRX 다 — 그 종목 주문은 NXT 에
    얹힐 수 없다. 대조로 못 찾아 기본값 NXT 로 취소했다가 "[507615] 넥스트레이드
    주문 불가 종목입니다" 로 거부됐다(2026-11-06 대한항공). None 은 판정 불가.

    SOR 로 낸 주문은 라우팅된 뒤엔 SOR 주문이 아니라 SOR 취소가 거부된다
    (2026-08-03 실측 "[571412] SOR정정 및 취소주문은 원주문이 SOR주문인 경우
    가능합니다"). NXT 주문은 KRX 조회에 잡히지 않으므로 이 대조가 판별력을 갖는다.

    status_fn(exchange) -> list[dict]  (각 dict 에 ord_no)
    """
    if nxt_listed is False:
        return "KRX"
    want = str(org_ord_no).strip()
    for ex in venues:
        try:
            rows = status_fn(ex) or []
        except Exception:
            continue
        if any(str(r.get("ord_no", "")).strip() == want for r in rows):
            return ex
    return default


QUOTE_SUFFIX = "_AL"   # 통합호가(KRX+NXT)


def quote_code(code: str) -> str:
    """시세조회용 종목코드 — 통합호가 접미사를 붙인다. 이미 접미사가 있으면 그대로.

    순수 6자리는 KRX 시세라 정규장(09:00~15:30) 밖에서는 종가에 멈춘다. 실측
    (2026-08-03 16:00, 삼성전자): 005930=239,500(종가 고정) vs _AL=241,000(NXT 실시간).
    _AL 은 NXT 미상장 종목도 KRX 값으로 채워준다(대한항공 003490: _NX=0, _AL=26,200).
    """
    c = str(code or "").strip().upper()
    if not c or "_" in c:
        return c
    return c + QUOTE_SUFFIX


# KRX 호가단위(2023 개편 통합표). (상한 미만, 단위)
_TICKS = ((2_000, 1), (5_000, 5), (20_000, 10), (50_000, 50),
          (200_000, 100), (500_000, 500))
_TICK_TOP = 1_000


def tick_size(price: int) -> int:
    """해당 가격대의 호가단위(원)."""
    p = int(price)
    for upper, unit in _TICKS:
        if p < upper:
            return unit
    return _TICK_TOP


def to_tick(price: int) -> int:
    """호가단위에 맞춰 내림. 지정가는 호가단위에 맞지 않으면 접수 거부된다.

    내림 결과는 같은 밴드 안에 머무르므로(밴드 시작값은 항상 그 단위의 배수)
    한 번의 내림으로 유효 호가가 된다.
    """
    p = int(price)
    if p <= 0:
        return 0
    unit = tick_size(p)
    return (p // unit) * unit


def align_tick(price: int, side: str) -> int:
    """지정가를 호가단위에 맞춘다 — 매수는 내림, 매도는 올림(불리한 쪽으로 밀지 않는다).

    통합시세(_AL)엔 NXT 중간가 체결이 섞여 반 호가(예: 224,750)가 찍히는데, 그대로
    지정가로 내면 [571557] 주문단가 오류로 거부된다(2026-11-02 삼성전자).
    올림이 밴드 경계를 넘어도(199,950→200,000) 밴드 시작값은 위 단위의 배수라 유효하다.
    """
    p = int(price)
    if str(side).upper() != "SELL":
        return to_tick(p)
    if p <= 0:
        return 0
    unit = tick_size(p)
    return -(-p // unit) * unit
