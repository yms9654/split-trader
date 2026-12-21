from datetime import date, datetime, time, timedelta, timezone
from enum import Enum
from zoneinfo import ZoneInfo

_ET = ZoneInfo("America/New_York")
# 프리마켓(04:00 ET)~애프터마켓 마감(20:00 ET) 전 구간 개장. 하나 API 실측:
# 프리마켓·애프터마켓 모두 시세·주문 접수 지원 확인. 시장가는 정규장(09:30~16:00)
# 에서만 허용하고 연장시간(프리/애프터)은 지정가로 전환한다. DST 는 ET 기준 자동 반영.
_OPEN = time(4, 0)
_REGULAR_OPEN = time(9, 30)   # 정규장 개시(시장가 주문 가능 시작)
_CLOSE = time(16, 0)          # 정규장 마감(시장가 종료 경계)
_EXT_CLOSE = time(20, 0)      # 애프터마켓 마감(개장 판정 경계)

_KST = ZoneInfo("Asia/Seoul")
_KRX_OPEN = time(9, 0)
_KRX_CLOSE = time(15, 30)
# 정규장 미체결 판정 시각 — 종가 동시호가 체결이 조회에 반영된 뒤(krx_order_expired).
_KRX_EXPIRY_SETTLE = time(15, 35)

# 넥스트레이드(NXT) 세션 경계(KST). 2026-08-03 실측으로 라우팅 수용을 확인했다.
#   프리 08:00~08:50 → NXT 만 개장
#   정규 09:00~15:20 → KRX·NXT 동시개장(SOR 로 최선집행)
#   종가 15:20~15:30 → KRX 종가 동시호가, NXT 메인 정지
#   애프터 15:40~20:00 → NXT 만 개장
# 경계 구간(08:50~09:00, 15:30~15:40)은 닫아 둔다. 거래소가 거부하면 사이드카가
# 접수 응답을 10초 기다렸다 돌아오므로(반행 방지 유계 대기), 틱마다 헛주문을 내면
# 그만큼 사이드카가 묶인다. 애프터 개시 시각은 단일가 구간이 껴 있어 불확실하니
# 보수적으로 15:40 부터 잡는다(정확한 경계는 실시간 장운영구분으로 대체 가능).
_NXT_PRE_OPEN = time(8, 0)
# 2027-01-18 부터 프리마켓 08:00~08:02 는 시가 단일가(주문을 모아 한 번에 체결)다.
# 그 사이 시세가 실제 체결가인지 미실측이라(전일 종가·예상체결가일 수 있다) 매매는
# 첫 체결가가 시세에 반영될 1분 여유를 두고 08:03 부터 시작한다.
_NXT_PRE_AUCTION_FROM = date(2027, 1, 18)
_NXT_PRE_OPEN_AFTER_AUCTION = time(8, 3)
_NXT_PRE_CLOSE = time(8, 50)
_KRX_CLOSING_AUCTION = time(15, 20)
_NXT_AFTER_OPEN = time(15, 40)
_NXT_AFTER_CLOSE = time(20, 0)
# KRX 애프터마켓 개시(2026-09-14 신설, 시간외단일가 폐지분 대체). 이 시각부터
# 두 거래소가 함께 열려 SOR 이 의미를 갖는다 — 그 전 20분은 NXT 단독이다.
_KRX_AFTER_OPEN = time(16, 0)


class KrSession(Enum):
    CLOSED = "CLOSED"
    PRE = "PRE"            # NXT 프리마켓
    REGULAR = "REGULAR"    # KRX·NXT 동시개장
    CLOSING = "CLOSING"    # KRX 종가 동시호가(NXT 메인 정지)
    AFTER = "AFTER"        # NXT 애프터마켓


# 세션별 주문 라우팅. 정규장만 두 거래소가 함께 열려 SOR 이 의미를 갖는다.
_SESSION_VENUE = {
    KrSession.PRE: "NXT",
    KrSession.REGULAR: "SOR",
    KrSession.CLOSING: "KRX",
    KrSession.AFTER: "NXT",     # 15:40~16:00 한정. 16:00 부터는 SOR(아래 참조)
}
# 미국 아침 애프터마켓 컷오프(KST): 하나 OCX 가 08:30 KST 부근 반복 불안정 + 그 시간
# 애프터마켓 유동성도 얇아, 아침 세션을 08:30 KST 까지만 운용한다. 17:00 KST 는
# 프리마켓 개시(여름 04:00 ET)이므로, 저녁 세션(17:00~)을 잘못 닫지 않도록 상한.
_US_MORNING_STOP = time(8, 30)
_KST_PREOPEN = time(17, 0)

# KRX 전 시장 휴장일(KST 날짜). 근거: 한국거래소 공지(2026-05-20 '6·3 지방선거일·
# 7·17 제헌절 전 시장 휴장'), 연말 폐장(12-31), 정규 공휴일·대체공휴일.
# 주말과 겹치는 휴일은 요일 판정으로 이미 걸러지나, 명시성을 위해 평일분을 등재한다.
# ★해마다 갱신 필요(연초 KRX 휴장일 확정 공지 반영).
KRX_HOLIDAYS: frozenset[date] = frozenset({
    date(2026, 1, 1),    # 신정(목)
    date(2026, 2, 16),   # 설 연휴(월)
    date(2026, 2, 17),   # 설날(화)
    date(2026, 2, 18),   # 설 연휴(수)
    date(2026, 3, 2),    # 삼일절 대체공휴일(월, 3·1 일요일)
    date(2026, 5, 1),    # 근로자의 날(금)
    date(2026, 5, 5),    # 어린이날(화)
    date(2026, 5, 25),   # 부처님오신날 대체공휴일(월, 5·24 일요일)
    date(2026, 6, 3),    # 제8회 전국동시지방선거(수)
    date(2026, 7, 17),   # 제헌절(금)
    date(2026, 8, 17),   # 광복절 대체공휴일(월, 8·15 토요일)
    date(2026, 9, 24),   # 추석 연휴(목)
    date(2026, 9, 25),   # 추석(금)
    date(2026, 10, 5),   # 개천절 대체공휴일(월, 10·3 토요일)
    date(2026, 10, 9),   # 한글날(금)
    date(2026, 12, 25),  # 성탄절(금)
    date(2026, 12, 31),  # 연말 폐장일(목)
    # 2027 — 정부 월력요항(2026-06-29 발표) 기준. 임시공휴일이 생기면 추가할 것.
    date(2027, 1, 1),    # 신정(금)
    date(2027, 2, 8),    # 설 연휴(월)
    date(2027, 2, 9),    # 설 대체공휴일(화, 설날 2·7 일요일)
    date(2027, 3, 1),    # 삼일절(월)
    date(2027, 5, 3),    # 노동절 대체공휴일(월, 5·1 토요일)
    date(2027, 5, 5),    # 어린이날(수)
    date(2027, 5, 13),   # 부처님오신날(목)
    date(2027, 7, 19),   # 제헌절 대체공휴일(월, 7·17 토요일)
    date(2027, 8, 16),   # 광복절 대체공휴일(월, 8·15 일요일)
    date(2027, 9, 14),   # 추석 연휴(화)
    date(2027, 9, 15),   # 추석(수)
    date(2027, 9, 16),   # 추석 연휴(목)
    date(2027, 10, 4),   # 개천절 대체공휴일(월, 10·3 일요일)
    date(2027, 10, 11),  # 한글날 대체공휴일(월, 10·9 토요일)
    date(2027, 12, 27),  # 성탄절 대체공휴일(월, 12·25 토요일)
    date(2027, 12, 31),  # 연말 폐장일(금)
})


def is_krx_holiday(now_utc: datetime | None = None) -> bool:
    """KRX 전 시장 휴장일(공휴일·임시공휴일·연말폐장) 여부 — KST 날짜 기준."""
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)
    return now_utc.astimezone(_KST).date() in KRX_HOLIDAYS


# 미국 증시(NYSE/NASDAQ) 휴장일 — **ET 날짜 기준**. 매년 갱신할 것.
# 2026-09-07 노동절에 앱이 그대로 떠서 시세가 빈 값으로 오고 502 가 로그를 채웠다.
# 그걸 장애로 오진했다 — 국내(KRX_HOLIDAYS)와 대칭 구조가 없어서다.
US_HOLIDAYS: dict[date, str] = {
    date(2026, 1, 1): "신정",
    date(2026, 1, 19): "마틴 루터 킹 데이",
    date(2026, 2, 16): "대통령의 날",
    date(2026, 4, 3): "성금요일",
    date(2026, 5, 25): "메모리얼 데이",
    date(2026, 6, 19): "준틴스",
    date(2026, 7, 3): "독립기념일(대체)",   # 7/4 토요일 → 금요일 휴장
    date(2026, 9, 7): "노동절",
    date(2026, 11, 26): "추수감사절",
    date(2026, 12, 25): "성탄절",
    date(2027, 1, 1): "신정",
    date(2027, 1, 18): "마틴 루터 킹 데이",
    date(2027, 2, 15): "대통령의 날",
    date(2027, 3, 26): "성금요일",
    date(2027, 5, 31): "메모리얼 데이",
    date(2027, 6, 18): "준틴스(대체)",      # 6/19 토요일 → 금요일 휴장
    date(2027, 7, 5): "독립기념일(대체)",   # 7/4 일요일 → 월요일 휴장
    date(2027, 9, 6): "노동절",
    date(2027, 11, 25): "추수감사절",
    date(2027, 12, 24): "성탄절(대체)",     # 12/25 토요일 → 금요일 휴장
}

# 조기폐장(13:00 ET 마감) — **휴장이 아니다.** 장은 열리므로 매매를 건너뛰면 안 된다.
US_EARLY_CLOSES: frozenset[date] = frozenset({
    date(2026, 11, 27),   # 추수감사절 다음날(금)
    date(2026, 12, 24),   # 크리스마스 이브(목)
    date(2027, 11, 26),   # 추수감사절 다음날(금)
})


def us_holiday_name(d: date) -> str:
    """휴장일이면 명칭, 아니면 빈 문자열."""
    return US_HOLIDAYS.get(d, "")


def is_us_holiday(now_utc: datetime | None = None) -> bool:
    """미국 증시 휴장일 여부 — **ET 날짜 기준**.

    KST 로 판정하면 안 된다: 한국시간 9/8 새벽 3시는 ET 로 아직 9/7(노동절)이라,
    휴장 세션을 개장으로 오판한다.
    """
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)
    return now_utc.astimezone(_ET).date() in US_HOLIDAYS


# 미국 23시간 거래(2026-12-07~): 전날 21:00 ET 주간거래(오버나잇)로 세션이 시작해
# 20:00 ET 애프터마켓으로 끝나고, 20:00~21:00 은 휴식. KST(겨울) 11:00 ~ 다음 날 10:00.
_US_DAY_BREAK = time(20, 0)          # 세션 끝 = 다음 세션 날짜의 시작 경계
_US_OVERNIGHT_OPEN = time(21, 0)     # 주간거래 개시(휴식 끝)


def us_trading_date(now: datetime | None = None) -> date:
    """세션 날짜(그 세션이 끝나는 ET 거래일). 20:00 ET 를 넘으면 다음 날 세션이다.

    ET 날짜를 그대로 쓰면 주간거래 중(KST 14:00 = ET 자정)에 날짜가 바뀌어 일일 한도·
    리포트가 세션 한가운데서 갈린다.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    et = now.astimezone(_ET)
    return (et + timedelta(hours=24 - _US_DAY_BREAK.hour)).date()


def _us_open_daytime(now_utc: datetime) -> bool:
    et = now_utc.astimezone(_ET)
    if _US_DAY_BREAK <= et.time() < _US_OVERNIGHT_OPEN:
        return False
    td = us_trading_date(now_utc)
    return td.weekday() < 5 and td not in US_HOLIDAYS


def is_us_market_open(now_utc: datetime | None = None, *, daytime: bool = False) -> bool:
    """미국장 매매 가능 여부. daytime=True(US_DAYTIME_TRADING) 면 주간거래 포함 23시간."""
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)
    if daytime:
        return _us_open_daytime(now_utc)
    et = now_utc.astimezone(_ET)
    if et.weekday() >= 5:  # 토(5)/일(6)
        return False
    if et.date() in US_HOLIDAYS:
        return False
    if not (_OPEN <= et.time() < _EXT_CLOSE):
        return False
    # 08:30 KST 이후 아침 구간은 매매 중단(하나 OCX 불안정 시간대 회피).
    kst_t = now_utc.astimezone(_KST).time()
    return not (_US_MORNING_STOP <= kst_t < _KST_PREOPEN)


def is_us_regular_session(now_utc: datetime | None = None) -> bool:
    """미국 정규장(09:30~16:00 ET, 평일) 여부. 시장가 주문 가능 시간대 판정용.

    프리마켓/애프터마켓(연장시간)은 시장가가 거부될 수 있어, 시장가 주문은
    이 구간에서만 허용하고 그 외엔 지정가로 전환한다(트레이더).
    """
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)
    et = now_utc.astimezone(_ET)
    if et.weekday() >= 5:
        return False
    return _REGULAR_OPEN <= et.time() < _CLOSE


def _nxt_pre_open(d: date) -> time:
    """그 날짜의 프리마켓 매매 시작 시각(KST). 시가 단일가 시행일부터 08:03."""
    return _NXT_PRE_OPEN_AFTER_AUCTION if d >= _NXT_PRE_AUCTION_FROM else _NXT_PRE_OPEN


def kr_session(now_utc: datetime | None = None) -> KrSession:
    """국내 세션 구분(KST). 주말·휴장일은 CLOSED."""
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)
    kst = now_utc.astimezone(_KST)
    if kst.weekday() >= 5 or kst.date() in KRX_HOLIDAYS:
        return KrSession.CLOSED
    t = kst.time()
    if _nxt_pre_open(kst.date()) <= t < _NXT_PRE_CLOSE:
        return KrSession.PRE
    if _KRX_OPEN <= t < _KRX_CLOSING_AUCTION:
        return KrSession.REGULAR
    if _KRX_CLOSING_AUCTION <= t < _KRX_CLOSE:
        return KrSession.CLOSING
    if _NXT_AFTER_OPEN <= t < _NXT_AFTER_CLOSE:
        return KrSession.AFTER
    return KrSession.CLOSED


def kr_session_hours(*, extended: bool = False, on: date | None = None) -> tuple[time, time]:
    """국내 매매 구간의 [시작, 끝) 시각(KST). 리포트·알림 표기용.

    술어(`is_kr_market_open`)는 "지금 열렸나"만 답한다. 리포트가
    "🕘 세션 08:00 ~ 20:00" 을 찍으려면 **시각 자체**가 필요한데, 그걸 스크립트가
    따로 들고 있으면 거래소가 시간을 바꿀 때 리포트만 조용히 틀린다. 경계는 이
    모듈에만 산다 — 여기 상수를 고치면 표기도 따라온다.

    `extended` 의미는 `is_kr_market_open` 과 같다: 꺼지면 09:00~15:30,
    켜지면 NXT 프리~애프터까지 포함해 08:00~20:00(2027-01-18 부터 08:03~20:00).
    `on` 은 기준 날짜(KST)이고 생략하면 오늘이다.
    """
    if extended:
        if on is None:
            on = datetime.now(_KST).date()
        return _nxt_pre_open(on), _NXT_AFTER_CLOSE
    return _KRX_OPEN, _KRX_CLOSE


def kr_order_venue(now_utc: datetime | None = None) -> str | None:
    """지금 주문을 보낼 거래소(KRX/SOR/NXT). 폐장이면 None.

    **애프터마켓은 16:00 을 경계로 갈린다**(2026-09-14 제도개편). KRX 애프터마켓이
    16:00 에 열리면서 두 거래소가 동시 경쟁매매에 들어가고, 키움 공지대로 SOR 이
    "20:00 까지" 확대 적용된다 — NXT 고정으로 두면 KRX 쪽 호가를 통째로 못 본다.
    15:40~16:00 은 KRX 가 아직 닫혀 있으니 종전대로 NXT 로 보낸다.
    """
    s = kr_session(now_utc)
    if s is KrSession.AFTER:
        if now_utc is None:
            now_utc = datetime.now(timezone.utc)
        return "SOR" if now_utc.astimezone(_KST).time() >= _KRX_AFTER_OPEN else "NXT"
    return _SESSION_VENUE.get(s)


def is_kr_regular_session(now_utc: datetime | None = None) -> bool:
    """시장가 주문을 허용해도 되는 구간인지(정규장·종가 동시호가).

    연장시간(프리·애프터)은 NXT 단독이라 호가가 얇아 시장가 슬리피지가 크다.
    미국 경로의 is_us_regular_session 과 같은 역할 — 트레이더가 이 판정으로
    시장가를 지정가로 전환한다.
    """
    return kr_session(now_utc) in (KrSession.REGULAR, KrSession.CLOSING)


def krx_order_expired(placed: datetime, now: datetime) -> bool:
    """정규장(09:00~15:30)에 접수된 주문이 정규장 종료를 넘겼는가 — KST 기준.

    **KRX 는 정규장 미체결을 애프터마켓으로 이전하지 않는다**(2026-09-14 제도개편).
    2026-09-21 부터는 KRX 가 15:40 에 자동취소까지 하지만 그건 **KRX 분에 한정**이다 —
    SOR 로 NXT 에 얹힌 주문은 애프터까지 살아 있어 여기서 걸러 취소해야 한다
    (`Trader._cancel_expired`). 그런데 opw00009 는 주문상태 필드를 주지 않아 소멸한
    주문도 조회에선 '잔량 있음'으로 보인다. 시각으로 판정할 수밖에 없다.

    **정규장 구간만 True.** NXT 는 프리~애프터 주문이 유지되므로 프리마켓·애프터마켓
    접수분은 여기서 False 여야 한다 — 살아 있는 주문을 지우면 전략이 재주문해
    중복 매수가 된다. 날짜가 다르면 '전일 미체결' 경로가 따로 처리하므로 False.

    **판정은 15:35 부터.** 15:30 에 체결된 종가 동시호가분은 opw00009 에 늦게 나온다
    (2026-11-06 대한항공: 15:30:14 에 확정해 203주 중 67주만 장부에 올렸다).
    KRX 자동취소(15:40)·애프터 개시(15:40) 전이라 취소는 여전히 제때 들어간다.
    """
    p, n = placed.astimezone(_KST), now.astimezone(_KST)
    if p.date() != n.date():
        return False
    return _KRX_OPEN <= p.time() < _KRX_CLOSE and n.time() >= _KRX_EXPIRY_SETTLE


def is_kr_market_open(now_utc: datetime | None = None, *,
                      extended: bool = False) -> bool:
    """국내 개장 여부. extended=False(기본)면 기존 09:00~15:30 그대로.

    extended=True 면 NXT 프리·애프터마켓까지 포함한다. 스위치를 분리해 둔 이유:
    연장시간 매매는 주문 라우팅(venue)·시장가 전환·취소 거래소 추적이 함께
    맞아야 동작한다. 하나라도 빠지면 전량 거부된다.
    """
    s = kr_session(now_utc)
    if s is KrSession.CLOSED:
        return False
    if extended:
        return True
    return s in (KrSession.REGULAR, KrSession.CLOSING)


def is_krx_market_open(now_utc: datetime | None = None) -> bool:
    """KRX 정규장 개장 여부(09:00~15:30 KST, 평일·비휴장일).

    공휴일·임시공휴일·연말폐장(KRX_HOLIDAYS)이면 False. 휴장일 오주문의
    최종 방어는 여전히 브로커 거부(RC)와 실주문 게이트가 담당한다(이중 방어).
    """
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)
    kst = now_utc.astimezone(_KST)
    if kst.weekday() >= 5:  # 토(5)/일(6)
        return False
    if kst.date() in KRX_HOLIDAYS:  # 공휴일·임시휴장·연말폐장
        return False
    return _KRX_OPEN <= kst.time() < _KRX_CLOSE


def us_session_window_kst(trading_date: date) -> tuple[str, str]:
    """세션 날짜의 [시작, 끝) — KST naive ISO('YYYY-MM-DDTHH:MM:SS'), DB KST ISO 와 사전식 비교용.

    세션 = 전날 20:00 ET ~ 당일 20:00 ET(휴식 포함, 23시간 거래 2026-12-07~).
    KST 겨울 D 10:00 ~ D+1 10:00, 여름 09:00 ~ 09:00. 구 운용(17:00~08:30 KST)도 이 안에 든다.
    """
    def kst(d: date) -> str:
        t = datetime.combine(d, _US_DAY_BREAK, tzinfo=_ET).astimezone(_KST)
        return t.strftime("%Y-%m-%dT%H:%M:%S")
    return kst(trading_date - timedelta(days=1)), kst(trading_date)


def us_report_session_date(now: datetime | None = None) -> date:
    """리포트가 다룰 세션 날짜 = 지금(ET)에서 4시간 전의 ET 날짜.

    리포트는 세션이 끝난 뒤(20:00 ET 이후, KST 10:15) 나간다 — 그 시각의 4시간 전은
    여전히 끝난 세션의 날짜다. 구 운용의 08:33 KST(18:33 ET) 리포트도 같은 세션을 고른다.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    return (now.astimezone(_ET) - timedelta(hours=4)).date()


def report_month_window(market: str, month: str) -> tuple[str, str]:
    """월간 집계 구간 [시작, 끝) — DB 의 KST ISO 와 사전식 비교용 문자열.

    미국 세션은 **KST 자정을 넘는다.** KST 달로 자르면 월말 세션이 두 달로 쪼개진다
    (2026-10-01: 9/30 세션 +$44.77 이 10월로 감). 그래서 미국 월은 세션 날짜로 묶는다
    → 경계 = 그 달 1일 세션의 시작(전날 20:00 ET = 1일 KST 10:00 겨울/09:00 여름).
    국내는 자정을 넘지 않으므로 KST 달력 월 그대로.
    """
    y, m = int(month[:4]), int(month[5:7])
    ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
    if market == "us":
        return (us_session_window_kst(date(y, m, 1))[0],
                us_session_window_kst(date(ny, nm, 1))[0])
    return f"{y:04d}-{m:02d}-01T00:00:00", f"{ny:04d}-{nm:02d}-01T00:00:00"
