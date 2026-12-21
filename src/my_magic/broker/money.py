"""통화 표시 유틸: money는 정수 USD 센트(×100). 표시 문자열만 USD로 포맷."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal


def fmt_usd(cents: int | None) -> str:
    """센트(int) → '$X.XX'. None/0/빈 값은 ''. 음수는 '-$X.XX'."""
    if not cents:
        return ""
    sign = "-" if cents < 0 else ""
    return f"{sign}${abs(cents) / 100:,.2f}"


def fmt_krw(won: int | None) -> str:
    """원(int, 1:1) → '1,234,567'. None/0/빈 값은 ''. 음수는 '-1,234'.

    국내는 원 정수 1:1(센트 아님)이므로 ÷100 하지 않고 기호도 붙이지 않는다.
    """
    if not won:
        return ""
    return f"{won:,}"


# --- UI 표시 통화(프로세스 1회 설정). 계산값이 아니라 표시 포맷만 좌우한다. ---
_display_currency = "USD"


def set_display_currency(currency: str) -> None:
    """UI 표시 통화 설정. 'KRW'(국내 원 1:1) | 'USD'(미국 센트). app 시작 시 1회."""
    global _display_currency
    _display_currency = "KRW" if str(currency).upper() == "KRW" else "USD"


def fmt_money(value: int | None) -> str:
    """표시 통화에 맞춰 금액 포맷. KRW=원 1:1, USD=센트(×100)→'$'."""
    return fmt_krw(value) if _display_currency == "KRW" else fmt_usd(value)


def fmt_usd_whole(cents: int | None) -> str:
    """센트(int) → '$X' (센트 없이 반올림). 금액 합계/손익 표시용."""
    if not cents:
        return ""
    sign = "-" if cents < 0 else ""
    return f"{sign}${round(abs(cents) / 100):,}"


def fmt_amount(value: int | None) -> str:
    """금액(합계·손익) 표시: KRW=원 1:1, USD=센트→'$' 반올림(센트 없음).

    주당 가격(현재가·평균단가)은 센트가 유의미하므로 fmt_money 를 쓰고,
    매입금액·평가금액·평가손익처럼 큰 합계에서만 센트를 생략한다.
    """
    return fmt_krw(value) if _display_currency == "KRW" else fmt_usd_whole(value)


def parse_krw(text: str | None) -> int | None:
    """'1,234,567' / '5000원' → 원(int). 빈 값은 None(전역값 해제 신호)."""
    if text is None:
        return None
    s = str(text).strip().replace(",", "").replace("원", "").strip()
    if s == "":
        return None
    neg = s.startswith("-")
    digits = "".join(ch for ch in s.lstrip("+-") if ch.isdigit())
    if not digits:
        return None
    v = int(digits)
    return -v if neg else v


def parse_money(text: str | None) -> int | None:
    """표시 통화 기준 입력 → 저장 정수(KRW=원 1:1, USD=센트 ×100). 빈 값은 None.

    fmt_money 의 역함수. 국내 앱은 사용자가 원 단위로, 미국 앱은 달러 단위로
    입력하며, 저장/엔진 단위(가격과 동일: 원 또는 센트)로 변환한다.
    """
    if text is None or str(text).strip() == "":
        return None
    return parse_krw(text) if _display_currency == "KRW" else parse_usd(text)


def parse_usd(text: str | None) -> int:
    """'$1,583.20' / '-$1.00' 등 → 센트(int). 빈 값은 0."""
    if not text:
        return 0
    s = text.strip().replace(",", "").replace("$", "")
    neg = s.startswith("-")
    s = s.lstrip("+-").strip()
    if not s:
        return 0
    # Decimal + ROUND_HALF_UP: 임포터 _to_cents 와 동일 규약(float 오차 회피)
    cents = int((Decimal(s) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return -cents if neg else cents
