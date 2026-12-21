"""수급·공매도·신용·외국인 TR 입력 사양. 순수 함수(OCX 비의존).

koatrinputlegend.ini + data/*.enc 실측(2026-11-18):
  OPT10059 종목별투자자기관별요청  일자 / 종목코드 / 금액수량구분(1금액 2수량)
                                    / 매매구분(0순매수) / 단위구분(1000천주 1단주)
  OPT10014 공매도추이요청          종목코드 / 시간구분(0시작일 1기간) / 시작일자 / 종료일자
  OPT10013 신용매매동향요청        종목코드 / 일자 / 조회구분(1융자 2대주)
  OPT10008 주식외국인요청          종목코드
  OPT90013 종목일별프로그램매매추이요청  시간일자구분(2일자별) / 금액수량구분 / 종목코드 / 날짜
전부 멀티데이터, 최신이 index 0. 연속조회 없이 1페이지만 쓴다(일별 100행 안팎).

종목코드는 원 6자리(KRX)로 보낸다. 수급·공매도는 거래소 집계 자료라 차트처럼
통합(_AL) 코드를 붙일 이유가 없다.
"""
from __future__ import annotations

# kind → (TR, RQName)
_SPEC = {
    "investor": ("opt10059", "종목별투자자기관별"),
    "short": ("opt10014", "공매도추이"),
    "credit": ("opt10013", "신용매매동향"),
    "foreign": ("opt10008", "주식외국인"),
    "program": ("opt90013", "종목일별프로그램매매추이"),
}
FLOW_KINDS = tuple(_SPEC)
FLOW_TRS = {tr: kind for kind, (tr, _) in _SPEC.items()}   # 콜백에서 TR→kind

# 출력 필드: kind → [(키, OCX 필드명, 변환)]. 변환 abs=부호 뗀 정수(가격·수량),
# signed=부호 보존 정수(순매수·증감), pct=float|None(비율, 빈값은 None).
FLOW_FIELDS = {
    "investor": [
        ("close", "현재가", "abs"), ("change_pct", "등락율", "pct"),
        ("volume", "누적거래량", "abs"),
        ("individual", "개인투자자", "signed"), ("foreign", "외국인투자자", "signed"),
        ("institution", "기관계", "signed"), ("fin_invest", "금융투자", "signed"),
        ("insurance", "보험", "signed"), ("trust", "투신", "signed"),
        ("other_fin", "기타금융", "signed"), ("bank", "은행", "signed"),
        ("pension", "연기금등", "signed"), ("private_fund", "사모펀드", "signed"),
        ("nation", "국가", "signed"), ("corp", "기타법인", "signed"),
        ("foreign_other", "내외국인", "signed"),
    ],
    "short": [
        ("close", "종가", "abs"), ("change_pct", "등락율", "pct"),
        ("volume", "거래량", "abs"), ("short_qty", "공매도량", "abs"),
        ("short_ratio", "매매비중", "pct"), ("short_amount", "공매도거래대금", "abs"),
        ("short_avg_price", "공매도평균가", "abs"),
    ],
    "credit": [
        ("close", "현재가", "abs"), ("volume", "거래량", "abs"),
        ("new", "신규", "abs"), ("repay", "상환", "abs"), ("balance", "잔고", "abs"),
        ("amount", "금액", "abs"), ("change", "대비", "signed"),
        ("supply_ratio", "공여율", "pct"), ("balance_ratio", "잔고율", "pct"),
    ],
    "foreign": [
        ("close", "종가", "abs"), ("volume", "거래량", "abs"),
        ("change_qty", "변동수량", "signed"), ("holdings", "보유주식수", "abs"),
        ("weight", "비중", "pct"), ("available", "취득가능주식수", "signed"),
        ("limit", "외국인한도", "abs"), ("limit_used", "한도소진률", "pct"),
    ],
    # 금액·수량 필드가 한 응답에 같이 온다. 금액 단위는 미실측.
    "program": [
        ("close", "현재가", "abs"), ("change_pct", "등락율", "pct"),
        ("volume", "거래량", "abs"),
        ("sell_amount", "프로그램매도금액", "abs"), ("buy_amount", "프로그램매수금액", "abs"),
        ("net_amount", "프로그램순매수금액", "signed"),
        ("sell_qty", "프로그램매도수량", "abs"), ("buy_qty", "프로그램매수수량", "abs"),
        ("net_qty", "프로그램순매수수량", "signed"),
    ],
}

_UNIT = {"qty": "2", "amount": "1"}


def flow_tr(kind: str) -> tuple[str, str]:
    """(TR코드, RQName). 모르는 kind 는 ValueError."""
    k = str(kind).strip().lower()
    if k not in _SPEC:
        raise ValueError(f"알 수 없는 수급 종류: {kind!r} (허용: {', '.join(_SPEC)})")
    return _SPEC[k]


def flow_request(kind: str, code: str, *, end_date: str, start_date: str = "",
                 unit: str = "qty") -> tuple[str, dict]:
    """(TR코드, SetInputValue 입력 dict).

    investor 의 기본은 순매수·수량(단주)이다. 금액 모드는 단위(원/백만원)를 아직
    실측하지 않았다 — 수량은 단위가 모호하지 않다.
    """
    tr, _ = flow_tr(kind)
    k = str(kind).strip().lower()
    code = str(code).strip()
    if k in ("investor", "program") and unit not in _UNIT:
        raise ValueError(f"알 수 없는 단위: {unit!r} (허용: {', '.join(_UNIT)})")
    if k == "program":
        return tr, {"시간일자구분": "2", "금액수량구분": _UNIT[unit],
                    "종목코드": code, "날짜": end_date}
    if k == "investor":
        return tr, {"일자": end_date, "종목코드": code,
                    "금액수량구분": _UNIT[unit], "매매구분": "0", "단위구분": "1"}
    if k == "short":
        return tr, {"종목코드": code, "시간구분": "1",
                    "시작일자": start_date, "종료일자": end_date}
    if k == "credit":
        return tr, {"종목코드": code, "일자": end_date, "조회구분": "1"}
    return tr, {"종목코드": code}
