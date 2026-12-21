"""저장 타임스탬프 정규화 — DB 에 기록되는 시각은 항상 KST(+09:00).

프로젝트 규약은 '모든 시간 한국시간'인데, 미국 컨트롤러가 now=_et_now 를 쓰는
탓에 realized_pnl.traded_at 에 ET 오프셋 행과 naive 행이 섞여 있었다(2026-08-03).
월 집계가 substr(traded_at,1,7) 문자열 기준이라 표기 혼재는 월 경계를 어긋나게 하고,
시간대별 분석도 불가능하게 만든다.

매매 판단용 시계(_now)는 시장별로 유지한다 — 미국 세션은 ET 하루가 자연스러운
단위이고, 일일 한도·주문조회 날짜가 거기에 묶여 있다. 바꾸는 것은 '저장 표기'뿐이다.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")


def to_kst(value: datetime | str | None) -> datetime | None:
    """datetime/ISO문자열 → KST aware datetime. naive 는 KST 로 간주."""
    if value is None:
        return None
    d = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).strip())
    if d.tzinfo is None:
        d = d.replace(tzinfo=KST)
    return d.astimezone(KST)


def to_kst_iso(value: datetime | str | None) -> str | None:
    """저장용 KST ISO8601 문자열(+09:00). 값이 없으면 None."""
    d = to_kst(value)
    return None if d is None else d.isoformat()
