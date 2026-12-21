"""백그라운드 매매 컨트롤러: 별도 스레드에서 async 매매 루프 구동.

UI 스레드와 매매 스레드는 각자 SQLite 연결을 연다(스레드 간 공유 불가).
같은 DB 파일을 보므로 UI는 폴링으로 최신 상태를 읽는다.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from datetime import datetime

from ..broker.factory import build_broker
from ..config.settings import Settings
from ..orchestrator.pricecache import PriceCache
from ..orchestrator.reconcile import check_drift
from ..orchestrator.runtime import run_supervised
from ..orchestrator.trader import Trader
from ..store.db import connect
from ..store.repository import Repository
from ..store.timeutil import KST
from ..web.status import status_path_for, write_status

log = logging.getLogger("my_magic.controller")

# 연장시간(프리·애프터)은 거래가 뜸해 30초 공백이 정상이다. 정규장 임계를 그대로 쓰면
# 오탐 ERROR 가 쌓여 진짜 장애가 묻힌다 — 실제 발생 7건 중 3건이 애프터마켓이었고
# 전부 1초 안에 자동 복구됐다(2026-09-08 분석).
_EXTENDED_FEED_MULTIPLIER = 4.0


def feed_stale_threshold(is_regular: bool, base: float = 30.0) -> float:
    """세션별 피드 정지 임계(초). 정규장 30s / 연장시간 120s."""
    return base if is_regular else base * _EXTENDED_FEED_MULTIPLIER


class TradingController:
    """WS 시세 피드를 상시 구동하고, 매매 실행(active)을 별도로 토글한다.

    start(): 앱 오픈 시 호출 → WS 피드가 항상 시세를 받아 PriceCache를 갱신.
    set_active(True): '시작' 버튼 → 매매 실행 활성화. set_active(False): '정지'.
    """

    def __init__(self, settings: Settings | None, db_path: str, *,
                 broker_factory=None, market_open_check=None, market_order_ok=None,
                 order_venue=None,
                 live_orders_allowed: bool = True,
                 daily_buy_cap: int | None = None,
                 daily_loss_limit: int | None = None,
                 commission_rate: float = 0.0, sell_tax_rate: float = 0.0,
                 auto_start: bool = False,
                 now=datetime.now,
                 feed_stale_seconds: float = 30.0,
                 regular_session_check=None,
                 session_day=None):
        # 일일 한도의 '하루'(Trader session_day). 미국=세션 날짜.
        self._session_day = session_day
        # 세션별 피드 임계 판정용. None 이면 정규장(엄격)으로 본다.
        self._regular_session_check = regular_session_check
        self.settings = settings
        self.db_path = db_path
        # 자동 시작: 앱 오픈 시 UI가 Dry-run 해제(실주문 게이트 열린 경우만)+매매 시작을
        # 자동 수행. 실주문 게이트는 우회하지 않는다(게이트 잠금 시 Dry 유지한 채 시작).
        self.auto_start = auto_start
        # 시장 시계: Trader 의 체결확인 조회일·일일한도 날짜 기준. 기기 로컬이 아니라
        # 시장 타임존(국내=KST, 미국=ET)을 주입해야 브로커의 주문일자(ORDR_DT)와 정합한다.
        self._now = now
        # 실주문 게이트: False면 Dry-run 해제를 거부하고 항상 Dry 유지(실계좌 오주문 방지).
        # 기본 True(모의/기존 동작 불변). 실계좌+KIWOOM_LIVE_ORDERS 미설정 시 False로 주입.
        self._live_orders_allowed = live_orders_allowed
        self._daily_buy_cap = daily_buy_cap        # 트레이더 일일 매수한도(원)
        self._daily_loss_limit = daily_loss_limit  # 트레이더 일일 손실한도(원)
        # 수수료 반영(순손익): 위탁수수료(편도) + 매도 거래세(매도분만). 시장별 요율 주입.
        self._commission_rate = commission_rate
        self._sell_tax_rate = sell_tax_rate
        # 피드 워치독: 마지막 tick 이후 이 시간(초) 넘게 시세가 없으면 경고(자동매매 중 피드 정지 감지).
        self._feed_stale_seconds = feed_stale_seconds
        self._last_tick_monotonic: float | None = None
        self._feed_warned = False
        # broker_factory() -> (client, realtime). 미지정 시 기존 키움 동작 재현.
        self._broker_factory = broker_factory or (
            lambda: build_broker("kiwoom", kiwoom_settings=self.settings))
        # ()->bool 게이트(예: 미국장 개장). None이면 항상 열림(키움 기본).
        self._market_open_check = market_open_check
        # ()->bool. 시장가 허용(정규장만). None이면 항상 허용.
        self._market_order_ok = market_order_ok
        # ()->str|None. 접수 시점의 거래소 라우팅(KRX/SOR/NXT). 미체결에 기록해 취소에 쓴다.
        self._order_venue = order_venue
        self._dry = True
        self._kill = False
        self._active = False          # 시작 전: 매매 실행 안 함(시세만)
        self._tick_seen = False       # 첫 tick 로깅용(피드 생존 확인)
        self.prices = PriceCache()    # UI가 읽는 실시간 시세 캐시
        self.names: dict[str, str] = {}    # 종목코드 → 종목명(ka10001)
        self.bases: dict[str, int] = {}    # 종목코드 → 기준가(전일종가) 등락률 계산용
        self.deposit: int | None = None    # 예수금(주문가능 현금). None=미조회(UI '—')
        self.account: dict | None = None   # 계좌 요약(예수금/총평가/평가손익/추정자산 등)
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._trader: Trader | None = None

    def set_active(self, value: bool) -> None:
        self._active = value
        if self._trader:
            self._trader.active = value

    def set_dry_run(self, value: bool) -> None:
        # 실주문 게이트: 허용 안 된 상태에서 Dry 해제 시도는 거부(항상 Dry 유지).
        if not value and not self._live_orders_allowed:
            log.warning("실주문 게이트 잠김 — Dry-run 해제 거부. 실계좌 실주문은 "
                        "KIWOOM_LIVE_ORDERS=1(국내) 또는 HANA_LIVE_ORDERS=1(미국) 로 "
                        "명시 활성화해야 합니다.")
            self._dry = True
            if self._trader:
                self._trader.dry_run = True
            return
        self._dry = value
        if self._trader:
            self._trader.dry_run = value

    def live_orders_allowed(self) -> bool:
        return self._live_orders_allowed

    def set_kill(self, value: bool) -> None:
        self._kill = value
        if self._trader:
            self._trader.kill_switch = value

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        """WS 피드 스레드 시작(멱등). 시세 수신은 여기서부터 항상 이뤄진다."""
        if self.is_running():
            return
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._loop and self._task:
            self._loop.call_soon_threadsafe(self._task.cancel)

    def _on_tick(self, code: str, price: int) -> None:
        """모든 tick: 시세 캐시 갱신 + 첫 tick은 피드 생존 로그 + 워치독 타임스탬프."""
        self.prices.set(code, price)
        self._last_tick_monotonic = time.monotonic()
        if not self._tick_seen:
            self._tick_seen = True
            log.info("실시간 시세 수신 시작: %s @ %s (피드 정상)", code, price)

    STATUS_EVERY_SEC = 30.0

    def maybe_write_status(self, mono: float | None = None) -> bool:
        """폰 상태 웹용 상태 파일(현재가·계좌·매매상태)을 30초마다 DB 옆에 쓴다.

        UI 타이머(1초)가 부른다. 쓰기 실패는 매매에 영향 없게 삼킨다. 기록했으면 True.
        """
        if self.db_path == ":memory:":
            return False
        mono = time.monotonic() if mono is None else mono
        last = getattr(self, "_status_written", None)
        if last is not None and mono - last < self.STATUS_EVERY_SEC:
            return False
        self._status_written = mono
        try:
            write_status(status_path_for(self.db_path), prices=self.prices.snapshot(),
                         account=self.account, active=self._active, dry_run=self._dry,
                         now=datetime.now(KST))
            return True
        except Exception:
            log.debug("상태 파일 기록 실패", exc_info=True)
            return False

    def feed_idle_seconds(self) -> float | None:
        """마지막 tick 이후 경과 초. 아직 tick 전이면 None."""
        if self._last_tick_monotonic is None:
            return None
        return time.monotonic() - self._last_tick_monotonic

    def check_feed_watchdog(self) -> bool:
        """피드 정지 감시(UI 타이머가 주기 호출). 처음 정지 진입 시 1회 경고, 복구 시 1회 안내.

        장이 열려 tick 이 와야 하는데(개장 게이트 통과) 임계 시간 넘게 없으면 stale.
        임계는 **세션별로 다르다** — 연장시간은 거래가 뜸해 30초 공백이 정상이다.
        반환값은 현재 stale 여부.
        """
        idle = self.feed_idle_seconds()
        if idle is None or not self.is_running():
            return False
        expect = self._market_open_check is None or self._market_open_check()
        # 세션 판정 함수가 없으면 보수적으로 정규장(엄격한 임계)으로 본다 —
        # 느슨한 쪽으로 기울면 진짜 피드 정지를 놓친다.
        check = getattr(self, "_regular_session_check", None)
        is_regular = True if check is None else bool(check())
        limit = feed_stale_threshold(is_regular, base=self._feed_stale_seconds)
        stale = expect and idle > limit
        if stale and not self._feed_warned:
            self._feed_warned = True
            log.error("피드 워치독: %.0f초 동안 시세 tick 없음 — WS 연결 확인 필요"
                      "(자동매매 중 피드 정지 의심)", idle)
        elif not stale and self._feed_warned:
            self._feed_warned = False
            log.info("피드 워치독: 시세 수신 정상 복구")
        return stale

    def _prime(self, client, codes, *, gap: float = 0.25, retries: int = 2,
               sleep=time.sleep) -> None:
        """종목별 ka10001로 종목명·현재가·기준가 초기 조회.

        모의서버 429(rate limit)를 피하려 호출 간격을 두고, 실패 시 재시도한다.
        실패는 종목 단위로 격리(한 종목 실패가 나머지를 막지 않음).

        실패 보고는 종목별이 아니라 마지막에 요약 1건으로 모은다. 사이드카가 죽으면
        전 종목이 같은 이유로 실패하는데, 종목마다 트레이스백을 찍으면 텔레그램 알림이
        폭주한다(2026-07-13 장애). 상세 트레이스백은 DEBUG 로만 남긴다.
        """
        failed: list[str] = []
        last_err: Exception | None = None
        for code in codes:
            for attempt in range(retries):
                try:
                    q = client.current_price(code)
                    if q.price > 0:
                        self.prices.set(code, q.price)
                    if q.name:
                        self.names[code] = q.name
                    if q.base_price > 0:
                        self.bases[code] = q.base_price
                    break
                except Exception as e:
                    last_err = e
                    if attempt + 1 >= retries:
                        failed.append(code)
                        log.debug("초기 시세/종목명 조회 실패: %s", code, exc_info=True)
                    else:
                        sleep(gap)
            sleep(gap)   # 다음 종목까지 간격(429 방지)

        if failed:
            log.error("초기 시세/종목명 조회 실패 %d종목: %s — 원인=%s: %s "
                      "(사이드카 확인 필요)", len(failed), ", ".join(failed),
                      type(last_err).__name__, last_err)

    def _refresh_account(self, client, repo=None) -> None:
        """브로커 계좌 요약 조회 → self.account(+self.deposit 파생).

        account() 미지원 브로커면 deposit() 로 폴백. 둘 다 실패/미지원이면 조용히 무시.
        repo 가 주어지면 조회 결과를 로그와 DB(account_snapshots)에 남긴다.
        """
        acct_fn = getattr(client, "account", None)
        if callable(acct_fn):
            try:
                self.account = dict(acct_fn())
                self.deposit = int(self.account.get("orderable")
                                   or self.account.get("deposit") or 0)
                self._record_account(self.account, repo)
                return
            except Exception:
                log.exception("계좌 요약 조회 실패")
        if self._refresh_deposit(client):
            self._record_account({"deposit": self.deposit}, repo)

    def _record_account(self, snap: dict, repo) -> None:
        """계좌 요약을 로그(금액 포함)와 DB 에 기록. 기록 실패는 매매에 영향 없게 삼킨다."""
        names = {"deposit": "예수금", "deposit_d2": "D+2", "orderable": "주문가능",
                 "total_buy": "총매입", "total_eval": "총평가", "est_asset": "추정자산"}
        log.info("계좌(국내 원, 미국 센트): %s", ", ".join(f"{label} {snap[k]:,}" for k, label in names.items()
                                       if snap.get(k) is not None))
        if repo is None:
            return
        try:
            repo.save_account_snapshot(snap)
        except Exception:
            log.exception("계좌 요약 기록 실패")

    def _refresh_deposit(self, client) -> bool:
        """브로커 예수금(주문가능 현금) 조회 → self.deposit. 미지원/실패 시 조용히 무시(False)."""
        fn = getattr(client, "deposit", None)
        if not callable(fn):
            return False
        try:
            self.deposit = int(fn())
            return True
        except Exception:
            log.exception("예수금 조회 실패")
            return False

    def _build_trader(self, repo, client) -> Trader:
        """Trader 를 컨트롤러 설정(게이트·한도·시장 시계)으로 조립한다."""
        return Trader(repo, client, dry_run=self._dry,
                      kill_switch=self._kill, active=self._active,
                      market_open_check=self._market_open_check,
                      market_order_ok=self._market_order_ok,
                      order_venue=self._order_venue,
                      daily_buy_cap=self._daily_buy_cap,
                      daily_loss_limit=self._daily_loss_limit,
                      commission_rate=self._commission_rate,
                      sell_tax_rate=self._sell_tax_rate,
                      now=self._now, session_day=self._session_day)

    def _code_provider(self, repo, client, codes):
        """매 폴링 라운드에 DB 종목 목록을 돌려주는 함수. 새 종목은 종목명·기준가를 먼저 시드한다.

        매매 루프 스레드에서 불리므로 같은 스레드의 repo 연결을 쓴다.
        """
        known = list(codes)

        def provide() -> list[str]:
            nonlocal known
            now = repo.load_all_stock_codes()
            added = [c for c in now if c not in known]
            removed = [c for c in known if c not in now]
            if added:
                self._prime(client, added)
                log.info("종목 추가 감지 — 재시작 없이 매매 대상에 포함: %s",
                         ", ".join(f"{self.names.get(c, c)}({c})" for c in added))
            if removed:
                log.info("종목 제거 감지 — 시세 조회 중단: %s",
                         ", ".join(f"{self.names.get(c, c)}({c})" for c in removed))
            known = now
            return now

        return provide

    def _run(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        repo = Repository(connect(self.db_path))
        client, realtime = self._broker_factory()
        self._trader = self._build_trader(repo, client)
        codes = repo.load_all_stock_codes()
        # 종목명·현재가·기준가를 REST(ka10001)로 시드 → 장 전/WS tick 전에도 잔고가 채워짐
        self._prime(client, codes)
        self._refresh_account(client, repo)   # 계좌 요약(예수금·평가·손익 등) 조회 → UI 표시
        # 전날 미체결의 체결분부터 확정한다 — 먼저 점검하면 전날 저녁 체결분이
        # '로컬 < 브로커' 오경보로 뜬다(2026-11-10 코웨이·KT&G, 1초 뒤 확정됨).
        try:
            self._trader.confirm_fills()
        except Exception:
            log.exception("시작 체결확인 실패 — 정합성 점검은 계속")
        # 시작 시 브로커 잔고와 정합성 점검(불일치 경고)
        try:
            for w in check_drift(client, repo):
                log.warning("정합성: %s", w)
        except Exception:
            log.exception("시작 reconcile 실패")
        log.info("실시간 매매 준비 완료 — %d종목 (dry_run=%s, active=%s). "
                 "'시작'을 누르면 매매 실행", len(codes), self._dry, self._active)
        try:
            # 폴링 피드면 라운드마다 DB 종목 목록을 다시 읽는다(종목 추가 시 재시작 불필요).
            feed_codes = (self._code_provider(repo, client, codes)
                          if getattr(realtime, "dynamic_codes", False) else codes)
            self._task = self._loop.create_task(
                run_supervised(realtime, self._trader, feed_codes,
                               on_tick=self._on_tick))
            self._loop.run_until_complete(self._task)
        except asyncio.CancelledError:
            log.info("매매 루프 정지")
        except Exception:
            log.exception("매매 루프 오류")
        finally:
            self._loop.close()
