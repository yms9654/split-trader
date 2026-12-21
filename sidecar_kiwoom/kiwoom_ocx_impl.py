"""키움 OpenAPI+ OCX 구동부(32bit, PyQt5 QAxWidget). 금액 KRW 원.

실 OCX 라 자동 테스트 불가 — smoke_kiwoom.py 로 실계좌 검증한다.
필드명(현재가/종목명/기준가/종목번호/보유수량/매입가)은 koa_devguide 초안 → 스모크 확정.
단일 스레드에서만 함수·이벤트 호출(제약).
"""
from __future__ import annotations

import sys
import time

from PyQt5.QAxContainer import QAxWidget
from PyQt5.QtCore import QEventLoop, QTimer
from PyQt5.QtWidgets import QApplication

from .chartspec import chart_request
from .flowspec import FLOW_TRS, flow_request, flow_tr
from .inflight import safe_print
from .orderspec import align_tick, cancel_type, quote_code, resolve_cancel_venue
from .orderspec import order_type as order_type_code
from .parse import (
    fix_korean, parse_account_eval, parse_balance_rows, parse_code_list,
    parse_deposit_detail, parse_price_fields,
)

_SCREENS = ("1000", "1001")   # 화면번호 번갈아
# 키움 TR 레이트리밋: 폭주 조회 시 -200(시세과부하). 최소 간격 + 백오프 재시도로 회피.
_MIN_TR_INTERVAL = 0.3        # TR 간 최소 간격(초)
_TR_RETRY = 3                 # -200 시 재시도 횟수
_TR_BACKOFF = 0.6            # 재시도 백오프 기준(초)
# 주문 접수(chejan) 유계 대기(ms). 거부는 chejan 이 오지 않아 무기한 대기 시 사이드카
# 전체가 반행한다. 정상 접수는 1초 내이므로 10초면 정상 경로엔 영향이 없다.
_ORDER_ACK_TIMEOUT_MS = 10_000
# TR 응답(OnReceiveTrData) 유계 대기(ms). 서버부하방지 제한(키움 미문서화)이나 OCX
# 정지로 응답이 영원히 안 오면 무기한 exec_() 가 사이드카 전체(/health 포함)를
# 반행시킨다(2026-08-19, 17000봉/19연속페이지 요청 중 실측 — CPU 는 유휴인데
# 프로세스가 완전히 멎었다). 정상 TR 은 1초 이내, 가장 느린 연속조회 페이지도
# 수 초 내로 온다. 502 로 변환되는 예외를 던지면 앱이 다음 틱에 재시도한다.
_TR_TIMEOUT_MS = 30_000
_MISSING = object()   # "응답 없음(시간초과)"과 "빈값이지만 진짜 응답"을 구분하는 표식
# 차트 연속조회 페이지 사이 페이싱. 19페이지를 틈 없이 몰아치는 것이 서버부하방지
# 제한을 유발했다(2026-08-19) — 개별 TR 간격(_MIN_TR_INTERVAL)과 별개로 필요.
_CHART_PAGE_GAP = 0.4


class RealOcx:
    def __init__(self, account: str):
        self.account = account.strip()
        self.logged_in = False
        # QAxWidget(OCX)은 QApplication 이 먼저 있어야 한다(사이드카 단독 기동 시 필수).
        self._app = QApplication.instance() or QApplication(sys.argv)
        self._ocx = QAxWidget("KHOPENAPI.KHOpenAPICtrl.1")
        self._loop: QEventLoop | None = None
        self._tr_data: dict | None = None
        self._eval: dict | None = None   # opw00018 단일데이터(계좌 평가 요약)
        self._rq_error: int = 0
        self._req_tr: str = ""        # 대기 중 TR(스테일 응답 무시용)
        self._awaiting_chejan: bool = False  # 주문 접수 대기 여부
        self._screen_i = 0
        self._last_ord_no = ""
        self._last_msg = ""          # OnReceiveMsg 최근 메시지(주문 거부 사유)
        self._prev_next = ""         # sPrevNext(연속조회 플래그, "2"=더 있음)
        self._fundamentals = None    # opt10001 재무 항목(콜백 안에서 파싱해 담는다)
        self._want_fundamentals = False   # 장중 시세 폴링 핫패스에선 끈다
        self._last_tr = 0.0          # 직전 TR 요청 시각(레이트리밋용)
        self._ocx.OnEventConnect.connect(self._on_connect)
        self._ocx.OnReceiveTrData.connect(self._on_tr)
        self._ocx.OnReceiveChejanData.connect(self._on_chejan)
        self._ocx.OnReceiveMsg.connect(self._on_msg)   # 주문 거부 사유 캡처

    # --- 로그인 ---
    def connect(self) -> None:
        self._loop = QEventLoop()
        self._ocx.dynamicCall("CommConnect()")
        self._loop.exec_()          # OnEventConnect 까지 대기(자동로그인 전제)

    def _on_connect(self, err_code: int) -> None:
        self.logged_in = (int(err_code) == 0)
        if self._loop:
            self._loop.quit()

    def _screen(self) -> str:
        s = _SCREENS[self._screen_i % len(_SCREENS)]
        self._screen_i += 1
        return s

    def _get(self, tr: str, rq: str, field: str, i: int = 0) -> str:
        # 키움 시그니처: GetCommData(TR코드, RQName, index, 항목명). 한글 인코딩 복원.
        raw = str(self._ocx.dynamicCall(
            "GetCommData(QString,QString,int,QString)", tr, rq, i, field)).strip()
        return fix_korean(raw)

    def _request(self, rq: str, tr: str, inputs: dict, prev_next: int = 0, *,
                 screen: str | None = None, kw_codes: list | None = None) -> None:
        """screen 생략 시 기존처럼 화면번호를 번갈아 쓴다. 연속조회는 devguide 규약대로
        1차·후속 요청이 **같은 화면번호**를 써야 하므로(화면=연속조회 커서 채널),
        get_chart 가 루프 진입 전 고른 화면번호를 넘겨 고정한다."""
        for k, v in inputs.items():
            self._ocx.dynamicCall("SetInputValue(QString,QString)", k, v)
        self._tr_data = _MISSING   # 응답 전 표식 — 빈 응답([]/{}) 을 시간초과로 오판 방지
        self._req_tr = tr          # 이번에 기다리는 TR(스테일 응답 구분용)
        self._rq_error = 0
        # 레이트리밋 + -200(시세과부하) 백오프 재시도
        for attempt in range(_TR_RETRY):
            gap = _MIN_TR_INTERVAL - (time.monotonic() - self._last_tr)
            if gap > 0:
                time.sleep(gap)
            self._loop = QEventLoop()
            if kw_codes is not None:
                # 복수종목 조회 — 응답 TR 은 OPTKWFID 고정(devguide CommKwRqData).
                ret = int(self._ocx.dynamicCall(
                    "CommKwRqData(QString,bool,int,int,QString,QString)",
                    ";".join(kw_codes), False, len(kw_codes), 0, rq,
                    screen or self._screen()) or 0)
            else:
                ret = int(self._ocx.dynamicCall(
                    "CommRqData(QString,QString,int,QString)", rq, tr, prev_next,
                    screen or self._screen()) or 0)
            self._last_tr = time.monotonic()
            if ret == 0:
                # 유계 대기 — 응답이 영원히 안 오면(서버부하방지 등) 사이드카 전체가
                # 반행한다(주문경로 _await_ack 와 동일 패턴, 2026-08-19).
                QTimer.singleShot(_TR_TIMEOUT_MS, self._loop.quit)
                self._loop.exec_()          # OnReceiveTrData 까지 대기
                if self._tr_data is _MISSING:
                    raise RuntimeError(
                        f"TR 응답 시간초과: {tr}({rq}) — {_TR_TIMEOUT_MS}ms 내 "
                        f"OnReceiveTrData 없음")
                return
            if ret == -200 and attempt < _TR_RETRY - 1:   # 시세 과부하 → 백오프 재시도
                time.sleep(_TR_BACKOFF * (attempt + 1))
                continue
            raise RuntimeError(f"CommRqData 실패 rq={rq} tr={tr} ret={ret}")

    def _on_tr(self, screen, rq, tr, record, prev, *_):
        # 요청한 TR이 아니면(다른 조회의 지연/스테일 응답) 무시 — 대기 루프 유지.
        # 개장 순간 시세(opt10001) 지연응답이 order_status(opw00009) 대기에 끼어들어
        # 엉뚱한 dict 를 반환하던 크래시(AttributeError 'str')를 원천 차단.
        if str(tr or "").upper() != str(getattr(self, "_req_tr", None) or "").upper():
            return
        self._prev_next = str(prev or "").strip()
        try:
            if tr == "opt10001":
                self._tr_data = parse_price_fields(lambda f: self._get(tr, rq, f))
                if getattr(self, "_want_fundamentals", False):
                    from .parse import parse_fundamentals
                    self._fundamentals = parse_fundamentals(
                        lambda f: self._get(tr, rq, f))
            elif tr == "opw00018":
                cnt = int(self._ocx.dynamicCall(
                    "GetRepeatCnt(QString,QString)", tr, rq) or 0)
                self._tr_data = parse_balance_rows(
                    lambda f, i: self._get(tr, rq, f, i), cnt)
                # 같은 응답의 단일데이터(총매입/총평가/평가손익/수익률/추정자산)도 캡처
                self._eval = parse_account_eval(lambda f: self._get(tr, rq, f))
            elif tr == "opw00001":
                self._tr_data = parse_deposit_detail(lambda f: self._get(tr, rq, f))
            elif tr == "opw00009":
                cnt = int(self._ocx.dynamicCall(
                    "GetRepeatCnt(QString,QString)", tr, rq) or 0)
                from .parse import parse_order_status_rows
                self._tr_data = parse_order_status_rows(
                    lambda f, i: self._get(tr, rq, f, i), cnt)
            elif tr == "opw00015":
                cnt = int(self._ocx.dynamicCall(
                    "GetRepeatCnt(QString,QString)", tr, rq) or 0)
                from .parse import parse_transaction_rows
                self._tr_data = parse_transaction_rows(
                    lambda f, i: self._get(tr, rq, f, i), cnt)
            elif str(tr).upper() == "OPTKWFID":
                cnt = int(self._ocx.dynamicCall(
                    "GetRepeatCnt(QString,QString)", tr, rq) or 0)
                from .parse import parse_multi_price_rows
                self._tr_data = parse_multi_price_rows(
                    lambda f, i: self._get(tr, rq, f, i), cnt)
            elif str(tr).lower() in FLOW_TRS:
                cnt = int(self._ocx.dynamicCall(
                    "GetRepeatCnt(QString,QString)", tr, rq) or 0)
                from .parse import parse_flow_rows
                self._tr_data = parse_flow_rows(
                    lambda f, i: self._get(tr, rq, f, i), cnt,
                    FLOW_TRS[str(tr).lower()])
            elif tr in ("opt10080", "opt10081", "opt20006"):
                cnt = int(self._ocx.dynamicCall(
                    "GetRepeatCnt(QString,QString)", tr, rq) or 0)
                from .parse import parse_chart_rows
                # 업종일봉(opt20006)도 필드가 주식 일봉과 같다(일자/현재가/시가…)
                kind = "min5" if tr == "opt10080" else "day"
                self._tr_data = parse_chart_rows(
                    lambda f, i: self._get(tr, rq, f, i), cnt, kind)
        finally:
            if self._loop:
                self._loop.quit()

    # --- OcxPort ---
    def get_transactions(self, start_date: str, end_date: str, *,
                         gubun: str = "1", code: str = "",
                         currency: str = "", product: str = "0") -> list[dict]:
        """위탁종합거래내역(OPW00015). 입출금·배당·환전 등 계좌 현금 흐름.

        gubun: 0=전체 1=입출금 2=입출고 3=매매 4=매수 5=매도 6=입금 7=출금
               A=예탁담보대출입금 F=환전
        product: 0=전체 1=국내주식 2=수익증권 3=해외주식 4=금융상품

        **조회기간 최대 1년**(ini 명시). 모의투자 미지원.
        연속조회를 쓰므로 화면번호를 고정하고 finally 에서 반드시 해제한다 —
        커서가 남은 화면은 다음 신규 요청에 무응답이 된다(2026-08-19 실측).
        """
        screen = self._screen()
        inputs = {
            "계좌번호": self.account, "비밀번호": "",
            "시작일자": start_date, "종료일자": end_date,
            "구분": gubun, "종목코드": code, "통화코드": currency,
            "상품구분": product, "비밀번호입력매체구분": "00",
            "고객정보제한여부": "N", "내부정보제한여부": "N",
            "원화대용입출금제외여부": "N", "해외거래소코드": "",
            "거래소구분": "%", "조회정렬구분": "2",   # 2=과거거래순
        }
        rows: list[dict] = []
        try:
            prev_next = 0
            for _ in range(50):                  # 폭주 방지 상한
                self._request("위탁종합거래내역", "opw00015", inputs,
                              prev_next=prev_next, screen=screen)
                batch = self._tr_data or []
                if not batch:
                    break
                seen = {(r["date"], r["seq"]) for r in rows}
                fresh = [r for r in batch if (r["date"], r["seq"]) not in seen]
                if not fresh:
                    break                        # 커서 어긋나 같은 배치 재응답
                rows.extend(fresh)
                if self._prev_next != "2":
                    break
                prev_next = 2
                time.sleep(_CHART_PAGE_GAP)
        finally:
            self._ocx.dynamicCall("DisconnectRealData(QString)", screen)
        return rows

    def get_chart(self, code: str, kind: str, count: int,
                  adjusted: bool = True) -> list[dict]:
        """차트 조회. 1회 한도(분봉 900 / 일봉 600)를 넘으면 연속조회로 이어붙인다.

        **연속조회 중간에 다른 TR 이 끼면 끊긴다**(devguide). 사이드카는 단일스레드라
        이 루프가 도는 동안 다른 요청이 끼어들지 않지만, 앱이 시세를 폴링하는 장중에는
        그 폴링이 끼어들어 실패한다 → 평일 20:05 이후에만 쓸 것.
        """
        tr, inputs = chart_request(kind, code, adjusted=adjusted)
        # 연속조회는 1차·후속 요청이 같은 화면번호를 공유해야 커서가 유지된다(devguide
        # [연속조회]). _screen() 을 루프마다 부르면 매 요청이 다른 채널로 나가
        # 키움이 1페이지를 재응답 — 누적기가 같은 배치를 계속 앞에 붙이게 된다.
        screen = self._screen()
        try:
            return self._chart_pages(tr, inputs, code, kind, count, screen)
        finally:
            # 화면을 반드시 놓아준다. 아래 루프는 개수를 채우면 _prev_next 가 아직 "2"인
            # 채로(=연속조회 커서가 열린 채로) 빠져나온다. 그 화면을 그대로 두면 커서가
            # 남아, _SCREENS 회전이 돌아왔을 때 키움이 신규(prev_next=0) 요청에 아예
            # 응답하지 않는다 — 화면 2개 × 커서 1개 누수 = 정확히 한 번 걸러 30초
            # 시간초과(2026-08-19 실측, 11회 연속 교대). 예외 경로가 더 확실히 더럽히므로
            # finally 로 건다. 이미 소진된 화면을 해제하는 것은 무해하다.
            self._ocx.dynamicCall("DisconnectRealData(QString)", screen)

    def _chart_pages(self, tr: str, inputs: dict, code: str, kind: str,
                     count: int, screen: str) -> list[dict]:
        """get_chart 의 연속조회 루프 본체 — 화면 해제(finally)와 분리해 둔다."""
        rows: list[dict] = []
        prev_next = 0
        for _ in range(200):                    # 폭주 방지 상한
            self._request("차트조회", tr, inputs, prev_next=prev_next, screen=screen)
            batch = self._tr_data or []
            if not batch:
                break
            # set 은 배치당 한 번만 만든다 — any(...) 안에 두면 batch 의 원소마다
            # 매번 rows 전체로 set 을 새로 짓는다. 900행 배치 × rows 16000+ 이면
            # 약 1.4억 연산(2026-08-19 실측 상황)이라 눈에 띄게 느려진다.
            existing_ts = {x.get("ts") for x in rows}
            if rows and any(r.get("ts") in existing_ts for r in batch):
                # 화면 커서가 어긋나 이전 배치가 재응답된 경우 — 조용히 중복 적재하면
                # 가격 시계열이 통째로 오염된다. 이어붙이지 말고 지금까지만 반환한다.
                print(f"[sidecar_kiwoom] get_chart 연속조회 중복 배치 감지 → 중단 "
                      f"(code={code}, kind={kind}, screen={screen})",
                      file=sys.stderr, flush=True)
                break
            rows = batch + rows                 # 앞선 배치가 더 과거 → 앞에 붙인다
            if len(rows) >= count or self._prev_next != "2":
                break
            prev_next = 2
            time.sleep(_CHART_PAGE_GAP)         # 연속페이지 폭주 → 서버부하방지 유발 회피
        return rows[-count:] if count else rows

    def get_flows(self, code: str, kind: str, *, start_date: str = "",
                  end_date: str = "", unit: str = "qty") -> list[dict]:
        """수급·공매도·신용·외국인 일별(flowspec). 1페이지(100행 안팎)만 받는다.

        연속조회는 하지 않지만 응답이 sPrevNext="2"(더 있음)로 오면 화면에 커서가
        남는다 — 회전하는 화면이 다음 신규 요청에 무응답이 되므로(2026-08-19 실측)
        get_chart 처럼 finally 에서 화면을 해제한다.
        """
        tr, inputs = flow_request(kind, code, start_date=start_date,
                                  end_date=end_date, unit=unit)
        _, rq = flow_tr(kind)
        screen = self._screen()
        try:
            self._request(rq, tr, inputs, screen=screen)
            rows = list(self._tr_data or [])
        finally:
            self._ocx.dynamicCall("DisconnectRealData(QString)", screen)
        if start_date:
            rows = [r for r in rows if r["date"] >= start_date]
        return rows

    def get_price(self, code: str) -> dict:
        # 통합호가(_AL)로 조회 — 정규장엔 KRX 와 같고, 정규장 밖에선 NXT 실시간가를 준다.
        # 실측(2026-08-03): 보유 9종목 전부 _AL 조회 성공. 만약을 위해 값이 비면
        # 원 코드(KRX)로 폴백한다.
        self._request("주식기본정보", "opt10001", {"종목코드": quote_code(code)})
        data = self._tr_data or {}
        if not int(data.get("price", 0) or 0):
            self._request("주식기본정보", "opt10001", {"종목코드": code})
            data = self._tr_data or {}
        return data or {"price": 0, "name": "", "base_price": 0}

    def get_nxt_codes(self) -> list[str]:
        """NXT(넥스트레이드) 취급 종목코드. TR 이 아니라 즉시 반환 함수라 대기가 없다.

        연장시간엔 NXT 만 열리므로 미상장 종목 주문은 반드시 거부된다. 거부는
        사이드카를 10초 묶으므로(유계 대기) 사전에 걸러야 한다. 시세 0 으로 추측하면
        '거래가 없을 뿐인 종목'을 배제할 수 있어 이 정식 목록을 쓴다.
        """
        raw = self._ocx.dynamicCall("GetCodeListByMarket(QString)", "NXT")
        return parse_code_list(raw)

    def get_prices(self, codes) -> list[dict]:
        """여러 종목 시세를 CommKwRqData 한 번(최대 100종목)으로 받는다.

        종목마다 opt10001 을 부르면 12종목·5초 폴링에 시간당 ~5,000건이 되어 키움
        '서버부하방지 제한' 메시지박스가 떠 사이드카가 통째로 멈췄다(2026-11-02,
        기동 후 ~60분마다 반복 — 재접속해야만 풀린다). 묶으면 라운드당 1건이다.
        응답에 없거나 가격이 0인 종목만 단건(get_price)으로 메운다.
        반환: 요청 순서대로 [{stock_code, price, name, base_price}, ...]
        """
        codes = [c for c in dict.fromkeys(str(c).strip() for c in codes) if c]
        if getattr(self, "_kw_unusable", False):
            return [{"stock_code": c, **self.get_price(c)} for c in codes]
        out = []
        for i in range(0, len(codes), 100):
            chunk = codes[i:i + 100]
            try:
                self._request("복수종목시세", "OPTKWFID", {},
                              kw_codes=[quote_code(c) for c in chunk])
            except RuntimeError as e:      # 실패·시간초과 → 아래 '통째로 빔' 처리로
                safe_print(f"[sidecar_kiwoom] 복수종목 시세 실패: {e}")
                self._tr_data = []
            got = {r.get("stock_code"): r for r in (self._tr_data or [])
                   if isinstance(r, dict) and int(r.get("price", 0) or 0)}
            if not got:
                # 통째로 비면(통합코드 미지원 등) 매 라운드 KW+단건 N건으로 오히려 는다.
                # 이 세션은 단건만 쓴다(재기동하면 다시 시도).
                self._kw_unusable = True
                safe_print("[sidecar_kiwoom] 복수종목 시세 응답 없음 — 단건 조회로 전환")
            for c in chunk:
                r = got.get(c)
                if not r or not int(r.get("price", 0) or 0):
                    r = {"stock_code": c, **self.get_price(c)}
                out.append(r)
        return out

    def get_names(self, codes) -> dict:
        """종목코드 → 종목명. TR 이 아니라 로컬 마스터 파일 조회라 대기도, 초당
        요청 제한도 없다(get_nxt_codes 와 같은 부류).

        모르는 코드도 빈 문자열로 키를 남긴다 — 빠뜨리면 호출자가 짝을 어긋나게 맞춘다.
        """
        out = {}
        for code in codes:
            raw = self._ocx.dynamicCall("GetMasterCodeName(QString)", code)
            out[code] = fix_korean(str(raw or "").strip())
        return out

    def get_fundamentals(self, code: str) -> dict:
        """OPT10001 의 재무 항목. get_price 와 같은 TR 이라 레이트리밋(초당 5건)을 탄다.

        **필드 읽기는 수신 콜백 안에서만 유효하다**(이벤트 루프 종료 후엔 빈값).
        그래서 _on_tr 이 파싱해 _fundamentals 에 담아 두는 방식을 쓴다 — opw00018 의
        _eval 과 같은 패턴이다. 시세 폴링(get_price)은 장중 핫패스라 재무 13개 필드를
        매번 읽지 않도록 플래그로 가른다.
        """
        self._fundamentals = None
        self._want_fundamentals = True
        try:
            self._request("주식기본정보", "opt10001", {"종목코드": quote_code(code)})
            if not (self._fundamentals or {}).get("name"):
                self._request("주식기본정보", "opt10001", {"종목코드": code})
        finally:
            self._want_fundamentals = False
        return self._fundamentals or {}

    def get_balance(self) -> list[dict]:
        self._request("계좌평가잔고", "opw00018", {
            "계좌번호": self.account, "비밀번호": "",
            "비밀번호입력매체구분": "00", "조회구분": "1", "거래소구분": "KRX"})
        return self._tr_data or []

    def _deposit_detail(self) -> dict:
        # 예수금상세현황(opw00001) 단일데이터 → {예수금, D+2, 주문가능금액}(원).
        # 조회구분 3(추정조회): 2(일반조회)는 당일 매도대금을 반영하지 않아 주문가능금액이
        # 아침 값에 고정된다 — 매수 게이트가 멈춘다(2026-11-10).
        self._request("예수금상세", "opw00001", {
            "계좌번호": self.account, "비밀번호": "",
            "비밀번호입력매체구분": "00", "조회구분": "3"})
        return dict(self._tr_data or {})

    def get_deposit(self) -> int:
        d = self._deposit_detail()
        return int(d.get("orderable") or d.get("deposit") or 0)

    def get_account(self) -> dict:
        # 예수금상세(opw00001) + 계좌평가 단일데이터(opw00018)를 합친 계좌 요약.
        d = self._deposit_detail()
        self._eval = None
        self._request("계좌평가잔고", "opw00018", {
            "계좌번호": self.account, "비밀번호": "",
            "비밀번호입력매체구분": "00", "조회구분": "1", "거래소구분": "KRX"})
        ev = dict(self._eval or {})
        return {"deposit": int(d.get("deposit", 0)),
                "deposit_d2": int(d.get("deposit_d2", 0)),
                "orderable": int(d.get("orderable", 0)), **ev}

    # --- 주문(P2) ---
    # 주문유형은 orderspec 이 거래소 라우팅(KRX/SOR/NXT)까지 함께 결정한다.

    def _await_ack(self) -> bool:
        """접수(OnReceiveChejanData) 를 유계 대기. True=접수, False=시간초과.

        거부된 주문은 chejan 이 오지 않는다. 무기한 exec_() 로 기다리면 단일스레드
        HTTP 서버가 통째로 갇혀 /health 조차 응답하지 않는 반행이 된다(2026-08-03
        NXT 스모크에서 재현: 장 마감 후 KRX 주문 1건으로 사이드카 전체 정지).
        정상 접수는 1초 내에 오므로 여유 있게 잡아도 정상 경로는 영향이 없다.
        """
        QTimer.singleShot(_ORDER_ACK_TIMEOUT_MS, self._loop.quit)
        self._loop.exec_()
        return bool(self._last_ord_no)

    def _reject_result(self) -> dict:
        """접수 미확인 결과 — OnReceiveMsg 로 받은 사유를 실어 보낸다."""
        msg = (self._last_msg or "").strip()
        return {"ord_no": "", "return_code": -901,
                "return_msg": f"접수 응답 없음(거부 추정){': ' + msg if msg else ''}"}

    def _on_msg(self, screen, rq, tr, msg):
        """주문 거부 사유는 여기로만 온다 — 버리면 원인 깜깜이가 된다.

        OCX 문자열은 cp949 바이트가 latin1 로 실려 오므로 복원해야 읽을 수 있다
        (미적용 시 '[505217] ÀåÁ¾·áµÇ¾ú½À´Ï´Ù.').
        """
        self._last_msg = fix_korean(str(msg or "").strip())

    def _on_chejan(self, gubun, item_cnt, fids):
        # 주문 접수 대기 중일 때만 처리(체결 chejan 이 TR 조회 대기 루프를 깨지 않게).
        if not getattr(self, "_awaiting_chejan", False):
            return
        # 접수/체결 시 주문번호(9203) 캡처
        no = str(self._ocx.dynamicCall("GetChejanData(int)", 9203) or "").strip()
        if no:
            self._last_ord_no = no
        if self._loop:
            self._loop.quit()

    def place_order(self, code, side, qty, price, order_type, venue="KRX") -> dict:
        hoga = "03" if (order_type == "MARKET" or price is None) else "00"
        # 지정가는 호가단위에 맞춘다(통합시세의 NXT 중간가 반 호가 → 571557 거부 방지).
        px = 0 if hoga == "03" else align_tick(int(price), side)
        gubun = order_type_code(side, venue)   # KRX 1/2, SOR 11/12, NXT 21/22
        self._last_ord_no = ""
        self._last_msg = ""          # 직전 주문의 사유가 섞이지 않게 초기화
        self._req_tr = ""            # chejan 대기 중 스테일 TR 응답 무시
        self._awaiting_chejan = True
        self._loop = QEventLoop()
        try:
            ret = int(self._ocx.dynamicCall(
                "SendOrder(QString,QString,QString,int,QString,int,int,QString,QString)",
                ["신규주문", self._screen(), self.account, gubun,
                 code, int(qty), px, hoga, ""]) or 0)
            if ret != 0:
                return {"ord_no": "", "return_code": ret, "return_msg": "SendOrder 실패"}
            if not self._await_ack():
                return self._reject_result()
            return {"ord_no": self._last_ord_no, "return_code": 0, "return_msg": "정상"}
        finally:
            self._awaiting_chejan = False

    def _resolve_order_venue(self, code, org_ord_no) -> str:
        """원주문이 얹힌 거래소. opw00009 출력의 거래소구분을 그대로 쓴다(1회 조회).

        필드가 비는 경우에만 거래소별 조회 대조로 폴백한다.
        """
        today = time.strftime("%Y%m%d")
        want = str(org_ord_no).strip()
        try:
            for r in self.get_order_status(start_date=today, end_date=today,
                                           code=code, exchange="%"):
                if str(r.get("ord_no", "")).strip() == want:
                    v = str(r.get("venue", "")).strip().upper()
                    if v in ("KRX", "NXT"):
                        return v
                    break
        except Exception:
            pass
        try:
            codes = set(self.get_nxt_codes())
        except Exception:
            codes = set()
        # 빈 목록은 '전부 미취급'이 아니라 '모름'이다 — 종전대로 조회 대조.
        nxt_listed = (str(code).strip() in codes) if codes else None
        return resolve_cancel_venue(
            org_ord_no,
            lambda ex: self.get_order_status(start_date=today, end_date=today,
                                             code=code, exchange=ex),
            nxt_listed=nxt_listed)

    def cancel_order(self, code, org_ord_no, qty, side, venue="KRX") -> dict:
        # side 필수 — KRX 는 매수취소(3)/매도취소(4)가 갈린다. SOR/NXT 는 공통(13/23).
        # venue="AUTO" 면 원주문이 얹힌 거래소를 조회로 해석한다.
        if str(venue).strip().upper() in ("AUTO", "SOR"):
            # SOR 은 취소 거래소가 될 수 없다 — 라우팅된 실제 거래소를 찾아야 한다.
            venue = self._resolve_order_venue(code, org_ord_no)
        gubun = cancel_type(side, venue)
        self._last_ord_no = ""
        self._last_msg = ""
        self._req_tr = ""
        self._awaiting_chejan = True
        self._loop = QEventLoop()
        try:
            ret = int(self._ocx.dynamicCall(
                "SendOrder(QString,QString,QString,int,QString,int,int,QString,QString)",
                ["취소주문", self._screen(), self.account, gubun,
                 code, int(qty), 0, "00", org_ord_no]) or 0)
            if ret != 0:
                return {"ord_no": "", "return_code": ret, "return_msg": "취소 실패"}
            if not self._await_ack():
                return self._reject_result()
            return {"ord_no": self._last_ord_no, "return_code": 0, "return_msg": "정상"}
        finally:
            self._awaiting_chejan = False

    def get_order_status(self, *, start_date, end_date, code=None, fill_state="0",
                         exchange="%") -> list:
        # opw00009 입력(koatrinputlegend.ini 준수). 과거 버그: 주문일자·비밀번호입력
        # 매체구분(필수) 누락 + 매도수구분/조회구분을 매매구분/체결구분(오타)로 보내
        # 필수입력 미충족 → 빈 응답 → 체결확인 실패. 스펙대로 교정.
        # 거래소구분: %=전체, KRX, NXT, SOR. 기본을 "%"(전체)로 둔다 — NXT 주문은
        # "KRX" 조회에 **전혀 잡히지 않는다**(2026-08-03 실측: NXT 주문번호가 KRX
        # 조회엔 없고 % 조회에만 있었다). KRX 고정이면 체결확인 폴링이 NXT 체결을
        # 영원히 미체결로 오판한다. "%" 는 KRX 결과의 상위집합이라 기존 경로도 안전.
        inputs = {
            "주문일자": start_date,           # YYYYMMDD (필수)
            "계좌번호": self.account,
            "비밀번호": "",
            "비밀번호입력매체구분": "00",       # 공백불가(필수)
            "주식채권구분": "0",               # 전체
            "시장구분": "0",                   # 전체
            "매도수구분": "0",                 # 전체(0)
            "조회구분": "1" if fill_state == "1" else "0",  # 0:전체 1:체결
            "거래소구분": exchange,
        }
        if code:
            inputs["종목코드"] = code
        self._request("주문체결현황", "opw00009", inputs)
        return self._tr_data or []
