"""국내 주문 거래소 결정 — 세션 + NXT 취급 여부.

연장시간(프리 08:00–08:50, 애프터 15:40–20:00)엔 NXT 만 열린다. NXT 미상장 종목
주문은 반드시 거부되고, 키움 사이드카는 거부 시 접수 이벤트가 오지 않아 10초를
기다렸다 돌아오므로(반행 방지 유계 대기) 앱의 10초 폴링과 맞물리면 사이드카가
상시 점유된다. 그래서 주문을 내기 전에 걸러야 한다.

취급 여부는 `GetCodeListByMarket("NXT")` 정식 목록으로 판정한다. 시세 0 으로
추측하면 '아직 체결이 없을 뿐인 종목'을 미상장으로 오판해 배제하게 된다.
"""
from __future__ import annotations

import logging
import time as _time

from .marketcalendar import kr_order_venue

log = logging.getLogger("my_magic.routing")

_DEFAULT_TTL = 3600.0     # NXT 취급 종목은 하루 중 바뀌지 않는다


class KrVenueRouter:
    """종목별 주문 거래소를 정한다. 지금 거래할 수 없으면 None."""

    def __init__(self, nxt_codes_fn, session_venue_fn=kr_order_venue,
                 ttl_sec: float = _DEFAULT_TTL, monotonic=_time.monotonic):
        self._fetch = nxt_codes_fn
        self._session_venue = session_venue_fn
        self._ttl = ttl_sec
        self._now = monotonic
        self._codes: set[str] | None = None
        self._at: float | None = None

    def _nxt_codes(self) -> set[str] | None:
        """NXT 취급 종목 집합. 조회 실패·빈 응답이면 None(판정 불가)."""
        now = self._now()
        if self._codes is not None and self._at is not None and \
                (now - self._at) < self._ttl:
            return self._codes
        try:
            codes = {str(c).strip() for c in (self._fetch() or []) if str(c).strip()}
        except Exception:
            log.warning("NXT 종목 목록 조회 실패 — 이번엔 판정 없이 통과시킨다", exc_info=True)
            return None
        if not codes:
            log.warning("NXT 종목 목록이 비어 있음 — 판정 없이 통과시킨다")
            return None
        self._codes, self._at = codes, now     # 실패는 캐시하지 않는다(일시 장애 복귀)
        return codes

    def venue_for(self, stock_code: str) -> str | None:
        venue = self._session_venue()
        if venue != "NXT":
            # 폐장(None)이거나 KRX 가 열린 세션(SOR/KRX) — 목록 조회가 불필요하다.
            return venue
        codes = self._nxt_codes()
        if codes is None:
            # 목록을 모를 땐 막지 않는다. 거부는 트레이더 쿨다운으로 묶이지만,
            # 조용히 전 종목을 막으면 연장시간 매매가 이유 없이 멈춘다.
            return venue
        if str(stock_code).strip() in codes:
            return "NXT"
        log.info("[%s] NXT 미취급 — 이 세션엔 주문하지 않는다", stock_code)
        return None
