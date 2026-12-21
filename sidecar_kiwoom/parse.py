"""키움 OCX TR 출력 → 도메인 dict 순수 변환. 금액은 KRW 원 정수.

koa_devguide 기준 초안 필드명(현재가/종목명/기준가/종목번호/보유수량/매입가).
실계좌 스모크로 확정한다. OCX GetCommData 는 공백 패딩 문자열을 주므로 strip 한다.
"""
from __future__ import annotations

from typing import Callable


def fix_korean(s: str) -> str:
    """키움 OCX 문자열 인코딩 복원 — cp949 바이트가 latin1 로 잘못 담겨 옴.

    'À¯ÇÑ¾çÇà' → '유한양행'. ASCII(숫자/영문)는 cp949 상위호환이라 무변화.
    이미 올바른 한글('삼성전자')은 encode('latin1')에서 실패 → 원문 반환(무해).
    """
    try:
        return s.encode("latin1").decode("cp949")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return s


def to_won(raw) -> int:
    """부호·콤마·공백 제거 후 절대값 정수. 빈값 0. (현재가 하락부호 → 양수 크기)"""
    s = str(raw).strip().replace(",", "")
    if not s:
        return 0
    neg = s.startswith("-")
    s = s.lstrip("+-")
    digits = "".join(ch for ch in s if ch.isdigit())
    n = int(digits) if digits else 0
    return n  # 크기만 사용(부호 제거)


def parse_price_fields(get: Callable[[str], str]) -> dict:
    """단일 데이터 OPT10001 출력. get(field)->str."""
    return {
        "price": to_won(get("현재가")),
        "name": str(get("종목명")).strip(),
        "base_price": to_won(get("기준가")),
    }


def to_signed_won(raw) -> int:
    """부호 보존 정수(콤마·공백 제거). 평가손익 등 음수 가능 금액용. 빈값 0."""
    s = str(raw).strip().replace(",", "")
    if not s:
        return 0
    neg = s.startswith("-")
    digits = "".join(ch for ch in s.lstrip("+-") if ch.isdigit())
    n = int(digits) if digits else 0
    return -n if neg else n


def to_pct(raw) -> float:
    """수익률 문자열('-15.98', '15.98%') → float. 빈값 0.0."""
    s = str(raw).strip().replace(",", "").rstrip("%")
    if not s:
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def to_opt_float(raw) -> float | None:
    """재무 수치 → float, **빈값/파싱불가는 None**(0 이 아니다).

    `to_won`/`to_pct` 는 빈값을 0 으로 만든다. 재무에서는 치명적이다 — 적자기업은
    PER 이 빈값으로 오는데 0 으로 뭉개면 '초저평가'로 오독되어, 정확히 걸러야 할
    종목이 필터를 통과한다. 부호도 반드시 보존한다(당기순이익 음수 = 적자).
    """
    s = str(raw).strip().replace(",", "").rstrip("%")
    if not s or s in ("-", "+"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _first_opt(get: Callable[[str], str], *fields: str) -> float | None:
    """후보 필드명 중 첫 번째로 값이 있는 것. OCX 필드명 표기 편차 흡수."""
    for f in fields:
        v = to_opt_float(get(f))
        if v is not None:
            return v
    return None


def _abs_opt(v: float | None) -> float | None:
    return None if v is None else abs(v)


def parse_fundamentals(get: Callable[[str], str]) -> dict:
    """OPT10001 단일데이터의 재무 항목.

    가격 경로만으로 고른 후보는 지속성이 없었다(설계서 §7). 재무는 국면보다 느리게
    변하므로 지속성 있는 선별 축이 될 수 있다. 값이 없으면 None — 호출자가
    '측정 안 됨'과 '0'을 구분할 수 있어야 한다.
    """
    return {
        "name": fix_korean(str(get("종목명")).strip()),
        "market_cap": _first_opt(get, "시가총액"),            # 억원
        "shares": _first_opt(get, "상장주식", "유통주식"),      # 천주
        "per": _first_opt(get, "PER"),
        "pbr": _first_opt(get, "PBR"),
        "roe": _first_opt(get, "ROE"),
        "eps": _first_opt(get, "EPS"),
        "bps": _first_opt(get, "BPS"),
        "revenue": _first_opt(get, "매출액", "매출"),          # 억원
        "operating_income": _first_opt(get, "영업이익"),        # 억원
        "net_income": _first_opt(get, "당기순이익"),            # 억원
        # 250최고/최저는 가격이라 음수일 수 없다. 키움은 250최저에 대비기호를 붙여
        # 음수로 준다(실측: 삼성전자 최고 380000 / 최저 '-67500') — 크기만 쓴다.
        "high_250": _abs_opt(_first_opt(get, "250최고")),
        "low_250": _abs_opt(_first_opt(get, "250최저")),
    }


def _first_won(get: Callable[[str], str], *fields: str) -> int:
    """후보 필드명 중 첫 번째 비어있지 않은 값(원). OCX 필드명 표기 편차 흡수."""
    for f in fields:
        v = to_won(get(f))
        if v:
            return v
    return 0


def parse_deposit_detail(get: Callable[[str], str]) -> dict:
    """단일 데이터 OPW00001(예수금상세현황) → 예수금/D+2추정예수금/주문가능금액(원).

    D+2 필드는 표기 편차(대소문자/공백)가 커서 후보를 순차 시도한다.
    """
    return {
        "deposit": to_won(get("예수금")),
        # d+2추정예수금 이 계좌에 따라 0으로 오면 출금가능금액(=주문가능 D+2)으로 대체.
        "deposit_d2": _first_won(get, "d+2추정예수금", "출금가능금액", "주문가능금액"),
        "orderable": to_won(get("주문가능금액")),
    }


def parse_deposit(get: Callable[[str], str]) -> int:
    """OPW00001 → 주문가능금액(원). 없으면 예수금 대체. (단일값 back-compat)."""
    d = parse_deposit_detail(get)
    return d["orderable"] if d["orderable"] else d["deposit"]


def parse_account_eval(get: Callable[[str], str]) -> dict:
    """단일 데이터 OPW00018(계좌평가잔고) 요약 → 총매입/총평가/평가손익/수익률/추정자산.

    총평가손익은 음수 가능(부호 보존). 수익률은 키움 총수익률 필드가 스케일된
    정수('-1598')로 와서 신뢰할 수 없어, 평가손익/총매입으로 직접 계산한다.
    """
    total_buy = to_won(get("총매입금액"))
    total_pnl = to_signed_won(get("총평가손익금액"))
    pct = round(total_pnl / total_buy * 100, 2) if total_buy else 0.0
    return {
        "total_buy": total_buy,
        "total_eval": to_won(get("총평가금액")),
        "total_pnl": total_pnl,
        "pnl_pct": pct,
        "est_asset": to_won(get("추정예탁자산")),
    }


def parse_code_list(raw) -> list[str]:
    """GetCodeListByMarket 반환값(';' 구분) → 종목코드 리스트. 빈 항목·공백 제거.

    끝에 구분자가 남아 빈 문자열이 딸려오므로 그대로 쓰면 안 된다.
    NXT 종목 여부는 시세 0 으로 추측하지 말고 이 목록으로 판정한다 —
    0 은 '미상장'일 수도 '아직 체결 없음'일 수도 있어 멀쩡한 종목을 배제할 위험이 있다.
    """
    return [c.strip() for c in str(raw or "").split(";") if c.strip()]


def _strip_code(raw) -> str:
    """종목번호 → 순수 6자리. 'A000100' → '000100', '*A328130' → '328130'.

    키움은 종목번호에 시장 접두('A')뿐 아니라 상태 표식('*' 등)을 덧붙여 준다
    (2026-08-03 실측: 루닛이 '*A328130' 으로 조회됨). 접두를 다 떼지 않으면
    종목코드 매칭이 어긋난다. 뒤에서부터 연속된 숫자만 취한다.
    """
    s = str(raw).strip()
    digits = ""
    for ch in reversed(s):
        if not ch.isdigit():
            break
        digits = ch + digits
    return digits or s


def parse_balance_rows(get: Callable[[str, int], str], count: int) -> list[dict]:
    """멀티 데이터 OPW00018 출력. get(field, i)->str, count=반복건수."""
    out = []
    for i in range(count):
        out.append({
            "stock_code": _strip_code(get("종목번호", i)),
            "qty": to_won(get("보유수량", i)),
            "avg_price": to_won(get("매입가", i)),
        })
    return out


_NO_ORIG = "0000000"   # 원주문번호 미지정(=신규주문) 표기


_OUT_WORDS = ("출금", "출고", "인출")
_IN_WORDS = ("입금", "입고")


def txn_direction(desc: str) -> str:
    """적요명 → "IN" | "OUT" | ""(판별 불가).

    OPW00015 출력엔 **부호도 구분 필드도 없다** — 방향은 적요명 문자열로만 판별된다.
    모르는 적요를 넘겨짚으면 합계가 조용히 틀어지므로 빈 문자열로 남긴다(합계 제외).

    출금을 먼저 본다: '대체입금이체출금' 처럼 두 단어가 다 들어간 문자열이 있는데,
    '입금'이 부분문자열로 있다고 입금으로 보면 반대로 집계된다.
    """
    s = str(desc or "")
    if any(w in s for w in _OUT_WORDS):
        return "OUT"
    if any(w in s for w in _IN_WORDS):
        return "IN"
    return ""


def parse_transaction_rows(get, count: int) -> list[dict]:
    """멀티 데이터 OPW00015(위탁종합거래내역) 출력 → 거래 목록. 금액 원.

    실계좌 프로브로 확정한 스펙(2026-09-05):
      * 값이 오는 필드는 9개 — 거래일자·거래번호·적요명·종목명·거래금액·수수료·
        정산금액·통화코드·처리시간. 그 외 후보(구분/잔고/입출금액 등)는 빈값이다.
      * 금액은 **15자리 0 패딩 문자열**("000000000279090").
      * **거래금액 ≠ 정산금액.** 배당은 세금이 빠져 정산금액이 작다
        (기업은행 279,090 → 236,120). 계좌에 실제로 꽂힌 건 정산금액이므로
        합계(signed)는 정산금액 기준으로 낸다.
    """
    out: list[dict] = []
    for i in range(count):
        date = str(get("거래일자", i) or "").strip()
        if not date:
            continue
        desc = str(get("적요명", i) or "").strip()
        settled = to_won(get("정산금액", i))
        direction = txn_direction(desc)
        out.append({
            "date": date,
            "time": str(get("처리시간", i) or "").strip(),
            "seq": str(get("거래번호", i) or "").strip(),
            "desc": desc,
            "name": fix_korean(str(get("종목명", i) or "").strip()),
            "amount": to_won(get("거래금액", i)),
            "fee": to_won(get("수수료", i)),
            "settled": settled,
            "currency": str(get("통화코드", i) or "").strip(),
            # SDK 정의엔 있으나 9월 프로브가 훑지 않은 필드(미실측, 빈값일 수 있다).
            "depositor": fix_korean(str(get("입금자", i) or "").strip()),
            "handler": fix_korean(str(get("처리자", i) or "").strip()),
            "media": fix_korean(str(get("매체구분명", i) or "").strip()),
            "direction": direction,
            # 방향을 모르면 0 — 잘못 더하는 것보다 빼는 게 낫다.
            "signed": settled if direction == "IN"
            else (-settled if direction == "OUT" else 0),
        })
    return out


def parse_order_status_rows(get, count: int) -> list[dict]:
    """멀티 데이터 OPW00009(계좌별주문체결현황) 출력 → 주문번호별 집계. 금액 원.

    실계좌 프로브로 확정한 스펙:
      * 출력은 **체결 단위로 여러 행**(예: 한 주문이 6+1+7주로 3행) → 주문번호로
        체결수량을 합산해야 총체결량이 나온다.
      * 필드명: 종목번호(A접두)·주문수량·체결수량·체결단가. **미체결수량 필드는
        없어** 주문수량−체결합계로 계산한다.
      * **주문상태 필드는 없다.** 대신 취소/정정은 자기 주문번호를 가진 **별도 행**
        으로 나오고, 원주문번호가 원주문을 가리키며 확인수량에 취소 수량이 실린다
        (2026-08-03 프로브: 0458000 → 원주문번호 0457981, 확인수량 1).
        이걸 안 쓰면 취소된 주문이 remain_qty 그대로 남아 영원히 미체결로 보이고,
        트레이더의 pending 이 안 지워져 그 (종목,차수)가 계속 막힌다.
      * 거래소구분(KRX/NXT)도 출력에 있다 → 취소를 어느 거래소로 낼지 바로 안다.
    """
    agg: dict[str, dict] = {}
    order: list[str] = []
    cancelled: dict[str, int] = {}   # 원주문번호 → 취소(확인)수량 합계
    is_cancel_row: set[str] = set()  # 취소/정정 주문 자신의 주문번호

    for i in range(count):
        ord_no = str(get("주문번호", i)).strip()
        if not ord_no:
            continue
        orig = str(get("원주문번호", i) or "").strip()
        if orig and orig.strip("0"):        # 0000000/공백이 아니면 취소·정정 행
            cancelled[orig] = cancelled.get(orig, 0) + to_won(get("확인수량", i))
            is_cancel_row.add(ord_no)
        if ord_no not in agg:
            agg[ord_no] = {
                "ordr_dt": "",
                "ord_no": ord_no,
                "stock_code": _strip_code(get("종목번호", i)),
                "order_qty": to_won(get("주문수량", i)),
                "filled_qty": 0,
                "fill_price": to_won(get("체결단가", i)),
                "remain_qty": 0,
                "status_code": "",
                "status_name": "",
                "reject_reason": "",
                "venue": str(get("거래소구분", i) or "").strip(),
            }
            order.append(ord_no)
        agg[ord_no]["filled_qty"] += to_won(get("체결수량", i))
        fp = to_won(get("체결단가", i))
        if fp:
            agg[ord_no]["fill_price"] = fp   # 최근 체결단가

    out = []
    for ord_no in order:
        r = agg[ord_no]
        cxl = cancelled.get(ord_no, 0)
        if ord_no in is_cancel_row:
            # 취소·정정 주문 자체는 열린 주문이 아니다(오늘 미체결 4건으로 보인 원인).
            r["remain_qty"] = 0
            r["status_name"] = "취소주문"
        else:
            r["remain_qty"] = max(0, r["order_qty"] - r["filled_qty"] - cxl)
            if cxl:
                # 트레이더의 _is_terminal_cancel 이 이 문자열을 본다.
                r["status_name"] = "취소"
        out.append(r)
    return out


_CHART_TS_FIELD = {"day": "일자", "min5": "체결시간"}


def parse_chart_rows(get, count: int, kind: str) -> list[dict]:
    """차트 TR(OPT10080/10081) 멀티데이터 → [{ts, open, high, low, close, volume}].

    키움은 **최신이 index 0** 이라 과거→현재로 뒤집어 돌려준다(지표는 시간 순서가 필요).
    하락 시 값에 부호가 붙어 오므로 to_won 으로 절대값 정수화한다.
    필드명은 2026-08-19 프로브로 확정.
    """
    ts_field = _CHART_TS_FIELD[kind]
    out = []
    for i in range(count):
        ts = str(get(ts_field, i)).strip()
        close = to_won(get("현재가", i))
        if not ts or not close:
            continue
        out.append({
            "ts": ts,
            "open": to_won(get("시가", i)),
            "high": to_won(get("고가", i)),
            "low": to_won(get("저가", i)),
            "close": close,
            "volume": to_won(get("거래량", i)),
        })
    out.reverse()
    return out


def parse_flow_rows(get, count: int, kind: str) -> list[dict]:
    """수급 TR(OPT10059/10014/10013/10008) 멀티데이터 → [{date, ...}] (과거→현재).

    필드 표는 flowspec.FLOW_FIELDS. 순매수·증감은 **부호가 정보**라 보존하고,
    비율은 빈값을 None 으로 남긴다('공매도 0%' 오독 방지). 일자 없는 행은 버린다.
    """
    from .flowspec import FLOW_FIELDS
    conv = {"abs": to_won, "signed": to_signed_won, "pct": to_opt_float}
    fields = FLOW_FIELDS[kind]
    out = []
    for i in range(int(count or 0)):
        date = str(get("일자", i)).strip()
        if not date:
            continue
        row = {"date": date}
        for key, field, how in fields:
            row[key] = conv[how](get(field, i))
        out.append(row)
    out.reverse()
    return out


def parse_multi_price_rows(get: Callable[[str, int], str], count: int) -> list[dict]:
    """복수종목 OPTKWFID(CommKwRqData) 멀티 출력. get(field, i)->str.

    통합(_AL)·NXT(_NX) 코드로 조회하면 종목코드에도 접미사가 붙어 오므로 떼어
    원 6자리 코드로 돌려준다(호출자는 원 코드로 짝을 맞춘다).
    """
    rows = []
    for i in range(int(count or 0)):
        code = str(get("종목코드", i)).strip().split("_")[0]
        rows.append({
            "stock_code": code,
            "price": to_won(get("현재가", i)),
            "name": str(get("종목명", i)).strip(),
            "base_price": to_won(get("기준가", i)),
        })
    return rows
