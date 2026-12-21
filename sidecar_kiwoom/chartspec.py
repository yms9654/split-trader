"""차트 TR 입력 사양 — 분봉/일봉 조회 파라미터. 순수 함수(OCX 비의존).

koatrinputlegend.ini 실측:
  OPT10080 주식분봉차트조회요청
      종목코드 / 틱범위(1,3,5,10,15,30,45,60분) / 수정주가구분 / 종가매매분봉
      주의: 건수 지정 불가, 1회 최대 900개
  OPT10081 주식일봉차트조회요청
      종목코드 / 기준일자(YYYYMMDD) / 수정주가구분
      주의: 건수 지정 불가, 1회 최대 600개
  OPT20006 업종일봉조회요청
      업종코드(001 코스피, 101 코스닥, 201 코스피200 …) / 기준일자 — data/opt20006.enc
      출력 필드는 주식 일봉과 같다(일자/현재가/시가/고가/저가/거래량). 1회 최대 600개.
"""
from __future__ import annotations

from .orderspec import quote_code

MAX_PER_CALL = {"min1": 900, "min5": 900, "day": 600, "index_day": 600}
# min5: 2026-08-19 실측 140봉/일(08:00~19:55, NXT 연장세션 포함 — 정규장만이던 78의
# 배 이상). 요청 크기 산정(연속조회 페이지 수)에만 쓴다. 연환산(round_trips_per_year)
# 에는 쓰지 않는다 — 연장세션 도입 전후로 값 자체가 안정적이지 않아 고정 상수로
# 연환산하면 부정확하다(stock_fitness.py/screen_nxt.py 가 표본의 실측 거래일수로
# 직접 환산한다).
# min1: 연장세션 08:00~20:00 기준 추정치(미실측). 요청 크기 산정에만 쓴다.
BARS_PER_DAY = {"min1": 700, "min5": 140, "day": 1, "index_day": 1}

_TR = {"min1": "opt10080", "min5": "opt10080", "day": "opt10081",
       "index_day": "opt20006"}


def chart_request(kind: str, code: str, *, base_date: str = "",
                  adjusted: bool = True) -> tuple[str, dict]:
    """(TR코드, SetInputValue 입력 dict). kind='min1'|'min5'|'day'.

    수정주가구분은 기본 1(보정). 0 으로 두면 액면분할이 -50% 폭락으로 보여
    MDD·최장연속하락 지표가 통째로 망가진다.
    """
    k = str(kind).strip().lower()
    if k not in _TR:
        raise ValueError(f"알 수 없는 차트 종류: {kind!r} (허용: {', '.join(_TR)})")
    if k == "index_day":
        # 업종코드는 종목코드가 아니다 — 통합(_AL) 접미사를 붙이지 않는다.
        return _TR[k], {"업종코드": str(code).strip(), "기준일자": base_date}
    inputs = {"종목코드": quote_code(code), "수정주가구분": "1" if adjusted else "0"}
    if k in ("min1", "min5"):
        inputs["틱범위"] = k[3:]
    else:
        inputs["기준일자"] = base_date
    return _TR[k], inputs
