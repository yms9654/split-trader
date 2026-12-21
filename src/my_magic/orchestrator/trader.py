"""매매 오케스트레이터: tick → 엔진 판단 → 안전장치 → 접수 → 체결확인 → 커밋.

체결확인(폴링) 모델:
  1) 접수(_execute): 주문 성공(return_code==0) 시 tranche 상태는 건드리지 않고
     PendingOrder 를 저장(repo + self.pending). '접수 ≠ 체결'.
  2) 중복 억제(on_tick): (code, level)에 미체결이 있으면 그 결정은 스킵(재주문 폭주 방지).
  3) 체결 스윕(confirm_fills): on_tick 진입부에서 쓰로틀 호출. order_status 1회 조회 →
     ord_no 매칭. 전량체결(remain_qty==0 & filled_qty>0)만 커밋(_commit_fill)하고
     pending 제거. 취소/거부는 pending 제거·상태 불변. 미체결/부분은 유지(부분체결 확정 금지).
  4) 재시작: __init__ 에서 repo.load_pending() 으로 self.pending 복원.
"""
from __future__ import annotations

import inspect
import logging
import math
from datetime import datetime, timedelta

from ..broker.models import PendingOrder
from ..engine.models import (
    Action, Decision, OrderType, Position, RealizedTrade, Tranche, TrancheStatus,
)
from ..engine.strategy import decide
from ..marketcalendar import KrSession, kr_session, krx_order_expired
from ..store.timeutil import to_kst

log = logging.getLogger("my_magic.trader")

# 정규장 만료 취소 재시도 한계. 취소를 못 보낸 주문은 살아 있을 수 있어 미체결을
# 유지하지만(중복 매수 방지), 영구 재시도는 그 차수를 영영 막고 거부 때마다
# 사이드카가 접수 응답을 기다리며 묶인다. 몇 번 해보고 포기하는 편이 싸다.
_EXPIRY_CANCEL_TRIES = 3


def _accepts_venue(fn) -> bool:
    """취소 콜러블이 venue 키워드를 받는가(시그니처를 못 읽으면 안 넘긴다)."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return "venue" in params or any(
        q.kind is inspect.Parameter.VAR_KEYWORD for q in params.values())


# 취소/거부(종결) 판정 키워드(best-effort). 애매하면 '유지'로 보수 처리하므로
# 명시적 취소/거부 신호만 종결로 본다. 어댑터별 상태코드 확정 전까지의 방어.
_CANCEL_KO = ("취소", "거부", "거절")
_CANCEL_EN = ("CANCEL", "REJECT")


class Trader:
    def __init__(self, repo, client, *, dry_run: bool = False,
                 kill_switch: bool = False, active: bool = True,
                 market_open_check=None, market_order_ok=None, order_venue=None,
                 now=datetime.now,
                 confirm_interval: float = 2.0,
                 cancel_cooldown: float = 60.0,
                 daily_buy_cap: int | None = None,
                 daily_loss_limit: int | None = None,
                 commission_rate: float = 0.0, sell_tax_rate: float = 0.0,
                 session_day=None):
        self.repo = repo
        self.client = client
        self.dry_run = dry_run
        self.kill_switch = kill_switch
        self.active = active   # False면 시세만 통과, 매매 실행 안 함(시작 전 상태)
        # ()->bool 콜러블. None이면 항상 열림(기존 키움 동작). False면 dry처럼 미주문.
        self.market_open_check = market_open_check
        # ()->bool. 시장가 주문 허용 여부(정규장만). None이면 항상 허용.
        # False면 시장가를 지정가로 전환(연장시간 시장가 거부·슬리피지 회피).
        self.market_order_ok = market_order_ok
        # (code)->str|None. 접수 시점의 거래소 라우팅(KRX/SOR/NXT). 미체결에 기록해
        # 취소 때 같은 거래소로 낸다. None 반환이면 그 종목은 이 세션에 거래 불가라
        # 결정을 스킵한다(연장시간 NXT 미상장). 인자 자체가 None이면 라우팅 미사용.
        self.order_venue = order_venue
        self._now = now
        # (now)->date. 일일 한도의 '하루'. None 이면 시계의 달력 날짜. 미국은 세션 날짜
        # (us_trading_date) — 주간거래 중 ET 자정에 한도가 리셋되지 않게(2026-12-07).
        self._session_day = session_day
        # 수수료 반영(순손익): 위탁수수료(편도, 매수·매도 공통) + 매도 거래세(매도분만).
        #   미국: commission 0.25%, tax 0.  국내: commission 0.015%, tax 0.20%(거래세+농특세).
        # 기본(0)이면 순손익 = 총손익(수수료 미반영).
        self.commission_rate = commission_rate
        self.sell_tax_rate = sell_tax_rate
        self.confirm_interval = confirm_interval   # 체결 스윕 최소 간격(초)
        # 일일 매수 한도(원): 당일 누적 매수 접수금액이 넘으면 추가 매수 거부. None=무제한.
        self.daily_buy_cap = daily_buy_cap
        self._buy_day: str | None = None      # 매수 누적 집계 대상 날짜(YYYY-MM-DD)
        self._buy_notional = 0                # 당일 누적 매수 접수금액
        # 일일 손실 한도(원, 양수): 당일 실현손익 ≤ -이 값이면 자동 정지(kill). None=무제한.
        self.daily_loss_limit = daily_loss_limit
        # 취소/거부 종결 후 그 (code, level) 재주문을 이 시간(초) 동안 보류(리젝트 스톰 방지).
        self.cancel_cooldown = cancel_cooldown
        self._cooldown: dict[tuple[str, int], datetime] = {}  # (code, level) -> 해제시각
        # 정규장 만료 취소의 주문번호별 시도 횟수(_EXPIRY_CANCEL_TRIES 에서 포기).
        self._expiry_cancel_tries: dict[str, int] = {}
        # 매수 전 주문가능금액 게이트(스펙 2026-07-25-pre-order-cash-gate):
        # 부족하면 주문을 내지 않고 전 매수 일시정지(브로커 거부 스톰 예방).
        self._orderable: int | None = None       # 캐시(KR=원, US=센트 — d.price 와 동일 단위)
        self._orderable_at: datetime | None = None   # 캐시 시각. None=무효(재조회)
        self._cash_paused = False                # 전 매수 일시정지 상태
        self._pause_min_cost = 0                 # 차단된 매수 최소 비용(재개 문턱)
        # 매도목표 근접 틱 계측(2026-07-28): "고가에 닿았는데 왜 안 팔았나" 의혹 시
        # 앱이 실제로 본 가격의 증거. (code, level) -> 마지막 로그 시각(스로틀).
        self._near_target_at: dict[tuple[str, int], datetime] = {}
        self._last_confirm: datetime | None = None
        # (code, level) -> PendingOrder. 재시작 시 repo 에서 복원(#5 갭 해결).
        self.pending: dict[tuple[str, int], PendingOrder] = {}
        self._cancel_requested: set[tuple[str, str]] = set()
        self._last_quote: dict[str, datetime] = {}
        # 복원 실패 시에도 빈 상태로 시작하지만, 이중주문 방어는 메모리 단일지점이 아니라
        # 접수 직전 repo.pending_for(DB 권위) 재확인으로 이중화되어 있다(_execute 참조).
        try:
            for p in self.repo.load_pending():
                self.pending[(p.stock_code, p.level)] = p
        except Exception:
            log.exception("미체결 주문 복원 실패 — 빈 상태로 시작(접수 시 DB 재확인이 이중주문 차단)")

    def on_tick(self, stock_code: str, price: int) -> list[Decision]:
        """한 종목의 가격 tick을 처리. 실행(접수)된 결정 목록을 반환."""
        if not self.active:
            return []          # 비활성: 매매 실행 없음(시세 갱신은 호출측 observer 담당)
        if self.order_venue is not None:
            now = self._now()
            prev = self._last_quote.get(stock_code)
            self._last_quote[stock_code] = now
            if prev and (now - prev).total_seconds() >= 16:
                log.info("[%s] KR_FEED gap_s=%.1f", stock_code, (now - prev).total_seconds())
        self._maybe_confirm()  # 진입부 체결 스윕(쓰로틀)
        self._check_loss_limit()   # 당일 손실한도 초과 시 자동 정지(kill)
        config = self.repo.load_stock_config(stock_code)
        position = self.repo.load_position(stock_code)
        self._log_near_sell_targets(config, position, price)
        # 전역 매수금액이 설정돼 있으면 종목별 invest_amount 대신 사용(UI에서 조정).
        # 눌림목 재진입: 완전 청산 상태에서만 마지막 청산가를 조회해 pullback 판정.
        pullback = self.repo.get_reentry_pullback_pct()
        last_exit = (self.repo.last_sell_price(stock_code)
                     if pullback > 0 and position.deepest_holding() is None else None)
        decisions = decide(config, position, price,
                           buy_amount=self.repo.get_buy_amount(),
                           reentry_pullback_pct=pullback, last_exit_price=last_exit)
        executed: list[Decision] = []
        for d in decisions:
            if (self.dry_run or self.kill_switch
                    or (self.market_open_check and not self.market_open_check())):
                reason = ("dry-run" if self.dry_run
                          else "kill" if self.kill_switch else "closed")
                log.info("[%s] 결정만(미주문): %s %d차 %d주 @%d",
                         reason, d.action.value, d.level, d.qty, d.price)
                continue
            # 중복 억제: 이미 이 (code, level)에 미체결 주문이 진행 중이면 재주문 안 함.
            if (stock_code, d.level) in self.pending:
                log.info("[%s] %d차 미체결 대기 중 — 재주문 스킵(%s)",
                         stock_code, d.level, d.action.value)
                continue
            # 이 세션에 이 종목을 거래할 수 있는가(연장시간 NXT 미상장 종목 배제).
            # 주문하면 반드시 거부되고, 거부 왕복이 사이드카를 10초 묶는다.
            if self.order_venue is not None and self.order_venue(stock_code) is None:
                log.info("[%s] %d차 이 세션엔 거래 불가(거래소 미취급) — 스킵(%s)",
                         stock_code, d.level, d.action.value)
                continue
            # 취소/거부 쿨다운: 방금 종결된 차수를 즉시 재주문하지 않는다(리젝트 스톰 방지).
            until = self._cooldown.get((stock_code, d.level))
            if until is not None and self._now() < until:
                log.info("[%s] %d차 취소/거부 쿨다운 — 재주문 보류(%s)",
                         stock_code, d.level, d.action.value)
                continue
            # 일일 매수 한도: 당일 누적 매수 접수금액이 상한을 넘으면 매수 거부.
            if d.action == Action.BUY and not self._buy_within_cap(d):
                continue
            # 주문가능금액 게이트: 부족하면 주문 자체를 내지 않는다(거부 스톰 예방).
            if d.action == Action.BUY and not self._cash_ok(stock_code, d):
                continue
            # 결정별 격리: 한 결정의 주문 실패가 이미 커밋된 효과/다른 결정을 망치지 않게.
            try:
                if self._execute(config, position, d):
                    if d.action == Action.BUY and self.daily_buy_cap is not None:
                        self._buy_notional += d.qty * d.price   # 접수 성공분만 누적
                    if d.action == Action.BUY:
                        # 접수된 현금이 증거금으로 잠김 → 다음 매수 결정에서 재조회.
                        self._orderable_at = None
                    executed.append(d)
            except Exception:
                log.exception("[%s] 결정 실행 실패: %s %d차", config.stock_code,
                              d.action.value, d.level)
                continue
        return executed

    # --- 일일 한도(매수/손실) ---

    def _day_key(self) -> str:
        return self._day_of(self._now()).isoformat()

    def _day_of(self, dt):
        """그 시각이 속한 매매일. 미국은 세션 날짜(주간거래는 전날 20:00 ET 에 시작), 국내는 달력 날짜.

        하나는 주문일자(ordr_dt)도 세션 날짜로 매긴다 — 2026-12-08 실측: KST 11:36(ET 12-07
        21:36) 주간거래 주문의 ordr_dt 가 20261208 이었다.
        """
        return self._session_day(dt) if self._session_day else dt.date()

    def _check_loss_limit(self) -> None:
        """당일 실현손익이 -daily_loss_limit 이하이면 자동 정지(kill). 재개는 수동."""
        if self.daily_loss_limit is None or self.kill_switch:
            return
        day = self._day_key()
        realized = self.repo.realized_total_on(day)
        if realized <= -self.daily_loss_limit:
            self.kill_switch = True
            log.error("일일 손실한도 도달(당일 실현 %+d원 ≤ -%d원) — 자동 정지(kill). "
                      "재개는 수동 확인 후.", realized, self.daily_loss_limit)

    def _buy_within_cap(self, d: Decision) -> bool:
        """당일 누적 매수 접수금액이 한도 내인지. 날짜가 바뀌면 누적을 리셋한다."""
        if self.daily_buy_cap is None:
            return True
        day = self._day_key()
        if self._buy_day != day:            # 새 날 → 누적 리셋
            self._buy_day = day
            self._buy_notional = 0
        notional = d.qty * d.price
        if self._buy_notional + notional > self.daily_buy_cap:
            log.warning("일일 매수한도 초과 — %d차 매수 스킵(당일 누적 %d + %d > %d원)",
                        d.level, self._buy_notional, notional, self.daily_buy_cap)
            return False
        return True

    # --- 매도목표 근접 틱 계측 -------------------------------------------
    # 틱 가격이 보유 차수 목표의 -1% 안이면 INFO 1줄(60초/차수 스로틀, 텔레그램 무관).
    NEAR_TARGET_BAND = 0.01
    NEAR_TARGET_INTERVAL = 60.0

    def _log_near_sell_targets(self, config, position: Position, price: int) -> None:
        """앱이 실제로 본 가격이 매도목표에 얼마나 근접했는지 증거를 남긴다.

        외부 차트의 '고가'와 브로커 피드가 다를 수 있어(시간외 배드틱 등),
        "목표 닿았는데 미매도" 의혹을 이 로그로 판정한다(2026-07-28 US 사례)."""
        for lvl, tr in position.tranches.items():
            if tr.status != TrancheStatus.HOLDING or tr.qty <= 0:
                continue
            lc = config.levels.get(lvl)
            if lc is None:
                continue
            target = tr.avg_buy_price * (1 + lc.profit_pct / 100)
            if price < target * (1 - self.NEAR_TARGET_BAND):
                continue
            key = (config.stock_code, lvl)
            now = self._now()
            last = self._near_target_at.get(key)
            if last is not None and (now - last).total_seconds() < self.NEAR_TARGET_INTERVAL:
                continue
            self._near_target_at[key] = now
            log.info("[%s] %d차 매도목표 %s: 현재 %d vs 목표 %.0f (%+.2f%%)",
                     config.stock_code, lvl,
                     "도달" if price >= target else "근접",
                     price, target, (price / target - 1) * 100)

    # --- 매수 전 주문가능금액 게이트 -------------------------------------
    # 하나 TR 5건/초 제한 때문에 매 틱 조회 금지 → 캐시 TTL(초). 매수 결정이 있을
    # 때만 lazy 조회하고, 접수/체결로 현금이 변한 직후엔 무효화해 즉시 재조회한다.
    CASH_TTL = 60.0

    def _get_orderable(self) -> int | None:
        """주문가능금액 캐시 반환. 미지원/조회 실패면 None(fail-open 신호).

        실패 시 이전 캐시를 유지하되 재시도도 TTL 로 묶는다(사이드카 이상 시
        틱마다 재조회 스팸 방지). 클라이언트에 account() 가 없으면 게이트 비활성.
        """
        account = getattr(self.client, "account", None)
        if account is None:
            return None
        now = self._now()
        if (self._orderable_at is None
                or (now - self._orderable_at).total_seconds() > self.CASH_TTL):
            try:
                acct = account()
                v = acct.get("orderable") if isinstance(acct, dict) else None
                if v is not None:
                    self._orderable = int(v)
            except Exception:
                log.debug("주문가능금액 조회 실패 — 이전 캐시 사용(fail-open)",
                          exc_info=True)
            self._orderable_at = now   # 실패해도 갱신 — 재시도를 TTL 로 스로틀
        return self._orderable

    def _cash_ok(self, stock_code: str, d: Decision) -> bool:
        """매수 비용(수수료 포함)이 주문가능금액 내인지. 부족하면 전 매수 일시정지.

        정지 진입·재개 각 1회만 warning(→텔레그램). 정지 중 추가 매수는 조용히
        스킵(스팸 0). 조회 불가면 통과(fail-open) — 최종 판정자는 브로커이고
        거부 사유 캡처가 백스톱. 입금·매도대금 결제로 회복되면 자동 재개 — 키움은
        당일 매도대금을 결제(D+2) 전엔 주문가능금액에 넣지 않는다(2026-11-10 확인).
        """
        orderable = self._get_orderable()
        if orderable is None:
            return True
        cost = math.ceil(d.qty * d.price * (1 + self.commission_rate))
        if self._cash_paused:
            if orderable < self._pause_min_cost:      # 아직 회복 전 — 조용히 스킵
                self._pause_min_cost = min(self._pause_min_cost, cost)
                return False
            self._cash_paused = False                 # 회복 → 재개(1회 알림)
            log.warning("매수 재개 — 주문가능금액 회복(가용 %d ≥ 필요 %d)",
                        orderable, self._pause_min_cost)
        if cost > orderable:
            self._cash_paused = True
            self._pause_min_cost = cost
            log.warning("[%s] 매수 일시정지 — 주문가능금액 부족(가용 %d < 필요 %d, "
                        "수수료 포함). 입금되거나 매도대금이 결제(국내 D+2)되면 자동 재개",
                        stock_code, orderable, cost)
            return False
        return True

    # --- 접수 (상태 불변, PendingOrder 저장) ---

    def _execute(self, config, position: Position, d: Decision) -> bool:
        """주문을 접수한다. 성공 시 tranche 는 건드리지 않고 PendingOrder 만 남긴다."""
        # 이중주문 방어(단일지점 아님): 메모리에 없더라도 DB 에 미체결이 있으면 재주문 금지.
        # 재시작 직후 load_pending 실패로 메모리가 비어도 DB(영속)가 최종 권위다. DB 접근이
        # 실패하면 예외가 on_tick 결정격리로 전파 → 이 결정 스킵(fail-safe: 불확실하면 미주문).
        existing = self.repo.pending_for(config.stock_code, d.level)
        if existing is not None:
            self.pending[(config.stock_code, d.level)] = existing   # 메모리 동기화(자가치유)
            log.warning("[%s] %d차 DB 미체결 존재(메모리 미동기) — 재주문 차단(주문번호 %s)",
                        config.stock_code, d.level, existing.ord_no)
            return False
        # 국내 연장장 시장가 매도만 목표가 이상 최저 호가로 전환한다.
        limit = d.price
        order_type = d.order_type
        if (order_type == OrderType.MARKET and self.market_order_ok is not None
                and not self.market_order_ok()):
            order_type = OrderType.LIMIT
            if self.order_venue is not None and d.action == Action.SELL:
                limit = self._kr_sell_limit(config, position, d.level)
            log.info("[%s] %d차 연장시간 — 시장가→지정가 전환(@%s)",
                     config.stock_code, d.level, limit)
        price_arg = None if order_type == OrderType.MARKET else limit
        if d.action == Action.BUY:
            res = self.client.place_buy(config.stock_code, d.qty,
                                        price=price_arg, order_type=order_type)
            side = "BUY"
        else:
            res = self.client.place_sell(config.stock_code, d.qty,
                                         price=price_arg, order_type=order_type)
            side = "SELL"
        if res.return_code != 0:
            # 접수 거부도 쿨다운을 건다. 거부는 pending 을 만들지 않아 중복 억제가
            # 걸리지 않으므로, 조건이 유지되는 한 매 tick 재시도한다. 키움 사이드카는
            # 거부 시 접수 이벤트가 오지 않아 10초를 기다렸다 돌아오므로(반행 방지
            # 유계 대기) 10초 폴링과 맞물려 사이드카가 상시 점유되고 다른 종목 시세까지
            # 굶는다. 연장시간엔 NXT 미상장 종목 주문이 반드시 거부되므로 현실적 위험이다.
            if self.cancel_cooldown > 0:
                self._cooldown[(config.stock_code, d.level)] = (
                    self._now() + timedelta(seconds=self.cancel_cooldown))
            log.warning("[%s] %s 거부: %s — 쿨다운 %.0fs",
                        config.stock_code, side, res.return_msg, self.cancel_cooldown)
            return False
        p = PendingOrder(
            ord_no=res.ord_no, stock_code=config.stock_code, level=d.level,
            side=side, qty=d.qty, price=limit, order_type=order_type.value,
            placed_at=self._now().isoformat(),
            # 접수 당시 라우팅을 남긴다 — 취소는 원주문이 얹힌 거래소로 내야 한다.
            venue=(self.order_venue(config.stock_code) or "") if self.order_venue else "")
        # 메모리 가드를 먼저 세운다: 스톰 차단(중복 억제)이 DB 쓰기 성공에 의존하면,
        # save_pending 이 실패할 때 실주문이 추적 없이 남아 매 tick 재발주된다(#1). 메모리
        # 가드는 무조건 세우고, 영속화 실패는 로깅만 한다(재시작 복원만 포기, 스톰은 차단).
        self.pending[(config.stock_code, d.level)] = p  # 메모리 캐시(중복 억제) — 먼저
        try:
            self.repo.save_pending(p)                   # 재시작 복원용 영속화
        except Exception:
            log.exception("[%s] %d차 미체결 영속화 실패 — 메모리 가드 유지(재주문 스톰 차단)",
                          config.stock_code, d.level)
        log.info("[%s] %s 접수(미체결 대기) %d차 %d주 @%s (주문번호 %s)",
                 config.stock_code, side, d.level, d.qty, limit, res.ord_no)
        return True

    # --- 체결 스윕 (쓰로틀) ---

    def _maybe_confirm(self) -> None:
        """confirm_interval 간격으로만 confirm_fills 실행(재조회 폭주 방지)."""
        now = self._now()
        if (self._last_confirm is not None
                and (now - self._last_confirm).total_seconds() < self.confirm_interval):
            return
        self.confirm_fills()
        self._last_confirm = now

    def confirm_fills(self) -> None:
        """미체결 주문을 order_status 로 조회해 종결분을 커밋/제거한다."""
        if not self.pending:
            return
        today = self._day_of(self._now()).strftime("%Y%m%d")
        try:
            statuses = self.client.order_status(start_date=today, end_date=today)
        except Exception:
            log.exception("체결확인 조회 실패 — 이번 스윕 건너뜀")
            return
        by_ord = {s.ord_no: s for s in statuses}
        for key, p in list(self.pending.items()):
            # 주문별 격리: 한 주문의 처리 실패가 스윕 전체(다른 주문·이 tick)를 망치지 않게.
            try:
                self._confirm_one(key, p, by_ord.get(p.ord_no), today)
            except Exception:
                log.exception("[%s] %d차 체결확인 처리 실패 — 이 주문 건너뜀",
                              p.stock_code, p.level)

    def _confirm_one(self, key, p: PendingOrder, s, today: str) -> None:
        if not str(p.ord_no).strip():
            # 주문번호 미확보(접수 응답 유실) pending: order_status 는 주문번호로
            # 매칭하므로 영원히 확인 불가 → (code, level) 이 무한 wedge 되어 정상
            # 재주문을 막는다. 추적 불가 고스트로 보고 정리한다(상태 불변). 실제
            # 체결됐다면 다음 reconcile 경고로 드러나 수동 정합화로 바로잡는다.
            self.repo.delete_pending(p.ord_no)
            self.pending.pop(key, None)
            log.warning("[%s] %d차 주문번호 미확보 pending 정리 — 추적 불가(reconcile로 검증)",
                        p.stock_code, p.level)
            return
        if s is None:
            # 조회에 없음. 같은 날이면 일시적 조회 누락일 수 있어 보수적 유지(애매하면 유지).
            # 접수일이 과거(전 세션)면 장마감 자동취소 등으로 소멸이 확정된 것(스펙 §5.4):
            # 종결 정리해 (code, level) 영구 wedge 를 막는다(상태 불변). 재진입은 전략에 위임.
            # 접수일 파싱 실패('')는 유지(보수적) — 확실히 과거일 때만 정리한다.
            placed = self._placed_day(p)
            if placed and placed < today:
                # 정리 전에 **접수일로 재조회**한다. order_status 는 오늘 구간만 보므로
                # 어제 주문은 애초에 안 나온다 — 그대로 지우면 부분체결분이 미아가 된다
                # (2026-08-27 S-Oil: 36주 중 12주만 체결, 브로커에만 남아 정합성 불일치).
                final = self._final_status(p, placed)
                if final is not None and final.filled_qty > 0:
                    self._commit_fill(p, final)
                    self.pending.pop(key, None)
                    log.warning("[%s] %d차 전일 부분체결 확정 — %d/%d주 @%d (주문번호 %s)",
                                p.stock_code, p.level, final.filled_qty, p.qty,
                                final.fill_price, p.ord_no)
                    return
                self.repo.delete_pending(p.ord_no)
                self.pending.pop(key, None)
                log.info("[%s] %d차 전일 미체결 소멸 확정 — 종결 정리(상태 불변, 접수일 %s)",
                         p.stock_code, p.level, placed)
            return
        if s.remain_qty == 0 and s.filled_qty > 0:
            # 전량 체결 → 커밋(체결+pending 제거를 단일 트랜잭션으로 원자화 → 재커밋 불가).
            self._commit_fill(p, s)
            self.pending.pop(key, None)   # DB pending 은 커밋 트랜잭션에서 이미 제거됨
        elif self._expired_at_regular_close(p):
            # 정규장 미체결은 애프터마켓으로 이전되지 않는다. 다만 키움 공지대로
            # **자동 취소되지도 않으므로**, 풀어주기 전에 취소를 내야 한다. 취소를
            # 못 보냈으면 주문이 살아 있을 수 있어 pending 을 유지한다(아래 참조).
            if not self._cancel_expired(p, s):
                return
            # 확정 직전에 다시 읽는다. 스윕 초입의 조회값은 묵어서, 그 사이 체결분을
            # 놓치면 브로커에만 남는다(2026-11-06 대한항공 67/203주). 취소 뒤엔 더 체결될
            # 수 없으니 이 값이 최종이다. 재조회가 실패하면 스윕 값으로 간다.
            fresh = self._final_status(p, today)
            if fresh is not None and fresh.filled_qty > s.filled_qty:
                s = fresh
            if s.filled_qty > 0:
                self._commit_fill(p, s)     # 부분체결분 확정(미아 방지)
                self.pending.pop(key, None)
                log.warning("[%s] %d차 정규장 종료 — 부분체결 확정 %d/%d주 @%d (주문번호 %s)",
                            p.stock_code, p.level, s.filled_qty, p.qty,
                            s.fill_price, p.ord_no)
            else:
                self.repo.delete_pending(p.ord_no)
                self.pending.pop(key, None)
                log.info("[%s] %d차 정규장 미체결 소멸 — 종결 정리(상태 불변, 접수 %s)",
                         p.stock_code, p.level, p.placed_at)
        elif self._is_terminal_cancel(s):
            if (p.placed_at, p.ord_no) in self._cancel_requested and s.remain_qty:
                return
            # 취소/거부 확정 → 상태 불변, 미체결 제거 + 쿨다운(즉시 재주문 방지).
            self.repo.delete_pending(p.ord_no)
            self.pending.pop(key, None)
            if self.cancel_cooldown > 0:
                self._cooldown[key] = self._now() + timedelta(seconds=self.cancel_cooldown)
            log.info("[%s] %d차 주문 종결(취소/거부) — 상태 불변(%s), 쿨다운 %.0fs",
                     p.stock_code, p.level, s.status_name, self.cancel_cooldown)
        else:
            self._review_kr_sell(p, s)

    @staticmethod
    def _kr_sell_limit(config, position, level):
        from sidecar_kiwoom.orderspec import align_tick
        avg = position.tranches[level].avg_buy_price
        return align_tick(round(avg * (1 + config.levels[level].profit_pct / 100)), "SELL")

    def _review_kr_sell(self, p, s):
        """취소 요청만 한다. 잔량 소멸 확인 후 기존 쿨다운과 새 틱 판단을 거친다."""
        key = (p.placed_at, p.ord_no)
        if (not self.order_venue or not self.active or self.dry_run or self.kill_switch
                or p.side != "SELL" or p.order_type != OrderType.LIMIT
                or p.venue not in ("NXT", "SOR") or key in self._cancel_requested
                or s.stock_code != p.stock_code or s.order_qty != p.qty
                or s.filled_qty or s.remain_qty != p.qty
                or (self.market_open_check and not self.market_open_check())):
            return
        now, placed = to_kst(self._now()), to_kst(p.placed_at)
        if not placed or placed.date() != now.date() or now - placed < timedelta(seconds=60):
            return
        session = kr_session(now)
        if not self.order_venue(p.stock_code) or session == KrSession.CLOSING:
            return
        config = self.repo.load_stock_config(p.stock_code)
        pos = self.repo.load_position(p.stock_code)
        if (not config.sell_enabled or config.sell_order_type != OrderType.MARKET
                or p.level not in pos.holding_levels() or pos.tranches[p.level].qty != p.qty):
            return
        migrate = kr_session(placed) == KrSession.PRE and session == KrSession.REGULAR
        if not migrate and p.price <= self._kr_sell_limit(config, pos, p.level):
            return
        self._cancel_requested.add(key)
        result = self.client.cancel(p.stock_code, org_ord_no=p.ord_no, qty=p.qty,
                                    side="SELL", venue=p.venue)
        log.info("[%s] %d차 연장장 매도 취소 요청 rc=%s — 원주문 종결 확인 대기",
                 p.stock_code, p.level, result.return_code)

    def _final_status(self, p: PendingOrder, placed: str):
        """접수일 구간으로 그 주문의 최종 상태를 다시 조회한다. 실패/미발견은 None.

        조회가 실패했는데 체결분이 있다고 가정하면 없는 물량을 장부에 만든다 —
        확실할 때만 확정하고, 애매하면 종전대로 정리한다(보수적).
        """
        try:
            rows = self.client.order_status(start_date=placed, end_date=placed,
                                            code=p.stock_code)
        except Exception:
            log.exception("[%s] %d차 접수일(%s) 재조회 실패 — 부분체결 확인 불가",
                          p.stock_code, p.level, placed)
            return None
        for s in rows or []:
            if str(getattr(s, "ord_no", "")).strip() == str(p.ord_no).strip():
                return s
        return None

    def _cancel_expired(self, p: PendingOrder, s) -> bool:
        """정규장 만료 주문에 취소를 낸다. 정리해도 되면 True.

        **왜 취소를 내는가** — 2026-09-21 부터 KRX 는 정규장 미체결을 **15:40 에 자동
        취소**한다(키움 공지, 그 전까지는 자동취소가 없었다). 그래도 우리가 15:30 에
        직접 취소를 내야 하는 이유가 셋이다.

        1. **자동취소는 KRX 에만 적용된다.** 정규장 주문은 SOR 로 나가므로 KRX 가
           아니라 NXT 에 얹혔을 수 있고, NXT 는 주문을 애프터까지 유지한다. opw00009
           로는 어느 쪽인지 알 수 없어, 지우기만 하면 살아 있는 주문을 잃고 전략이
           재주문해 **중복 매수**가 된다. 취소를 내면 어느 쪽이든 결과가 같아진다.
        2. 15:30~15:40 은 자동취소 전이라 KRX 분도 아직 살아 있다 — 그 구간에서는
           우리 취소만이 주문을 없앤다.
        3. 지우기만 하면 매수는 주문가능금액이, 매도는 매도가능수량이 묶인 채 남아
           애프터마켓 재주문이 조용히 거부된다.

        15:40 이후 KRX 분에 낸 취소가 거부되는 것은 **정상 경로**다(아래 return_code≠0).

        **실패하면 유지한다(False).** 취소 응답을 못 받았는데 풀어주는 게 최악이다.
        거부 응답(return_code≠0)은 '그 주문이 이미 없다'는 뜻이라 정리해도 된다.
        다만 영구 재시도는 그 차수를 영영 막고 사이드카도 묶으므로 한계 후엔 포기한다.
        """
        if self.dry_run:
            return True        # 모의매매는 브로커를 건드리지 않는다
        cancel = getattr(self.client, "cancel", None)
        if cancel is None:
            return True        # 취소를 지원하지 않는 브로커(구 어댑터) — 종전 동작
        qty = s.remain_qty if s.remain_qty > 0 else p.qty   # 잔량만 취소(초과분은 거부)
        tries = self._expiry_cancel_tries.get(p.ord_no, 0) + 1
        self._expiry_cancel_tries[p.ord_no] = tries
        # venue 는 키움 OCX 어댑터만 받는다(하나·시뮬은 원주문번호로 거래소를 안다).
        # 무조건 넘기면 TypeError 로 취소가 통째로 실패한다.
        kw = {"venue": p.venue} if _accepts_venue(cancel) else {}
        try:
            res = cancel(p.stock_code, org_ord_no=p.ord_no, qty=qty, side=p.side, **kw)
        except Exception:
            if tries >= _EXPIRY_CANCEL_TRIES:
                log.warning("[%s] %d차 정규장 만료 취소 %d회 실패 — 미체결을 정리한다"
                            "(주문번호 %s). 브로커에 주문이 남아 있을 수 있으니 확인할 것",
                            p.stock_code, p.level, tries, p.ord_no, exc_info=True)
                self._expiry_cancel_tries.pop(p.ord_no, None)
                return True
            log.warning("[%s] %d차 정규장 만료 취소 실패(%d/%d) — 미체결 유지, 다음 스윕에 재시도",
                        p.stock_code, p.level, tries, _EXPIRY_CANCEL_TRIES, exc_info=True)
            return False
        self._expiry_cancel_tries.pop(p.ord_no, None)
        if res.return_code != 0:
            # 이미 소멸한 주문에 낸 취소 — 정상 경로다(KRX 에 얹혔던 경우).
            log.info("[%s] %d차 정규장 만료 취소 거부(%s) — 이미 소멸한 주문으로 보고 정리",
                     p.stock_code, p.level, res.return_msg)
        else:
            log.info("[%s] %d차 정규장 만료 — 미체결 %d주 취소 접수(%s, 주문번호 %s)",
                     p.stock_code, p.level, qty, p.venue or "KRX", p.ord_no)
        return True

    def _expired_at_regular_close(self, p: PendingOrder) -> bool:
        """정규장에 접수된 주문이 정규장 종료(15:30)를 넘겼는가.

        **KRX 는 정규장 미체결을 애프터마켓으로 이전하지 않는다**(2026-09-14 제도개편,
        키움 공지). 그런데 opw00009 는 주문상태 필드를 주지 않아 소멸한 주문도 조회에선
        '잔량 있음'으로 보인다 — `_is_terminal_cancel` 이 발동하지 못해 pending 이 다음
        날까지 남고, 그 (종목,차수)가 애프터마켓 4시간 내내 막힌다.

        **정규장 경계만 본다.** NXT 는 프리~애프터 주문이 유지되므로, 프리마켓 주문을
        정규장 진입 시 지우면 살아 있는 주문을 잃고 전략이 재주문해 중복 매수가 된다.
        접수시각을 못 읽으면 보수적으로 False(유지).
        """
        try:
            placed = to_kst(p.placed_at)
            now = to_kst(self._now())
        except (ValueError, TypeError):
            return False      # 접수시각을 못 읽으면 보수적으로 유지
        if placed is None or now is None:
            return False
        return krx_order_expired(placed, now)

    def _placed_day(self, p: PendingOrder) -> str:
        """접수 시각이 속한 매매일(YYYYMMDD) — 조회 날짜(today)와 같은 기준. 파싱 실패는 빈 문자열.

        placed_at 은 KST 로 저장된다. 날짜부를 그대로 쓰면 미국 주문이 ET 기준 조회일과
        어긋난다(KST 자정 이후 접수분이 하루 늦게 '과거'가 되고, 재조회도 엉뚱한 날짜로 간다).
        """
        try:
            return self._day_of(datetime.fromisoformat(p.placed_at)).strftime("%Y%m%d")
        except Exception:
            return ""

    @staticmethod
    def _is_terminal_cancel(s) -> bool:
        """취소/거부 종결 여부(best-effort). 부분체결분이 있으면 보수적으로 유지."""
        if s.filled_qty > 0:
            return False
        blob = f"{s.status_name} {s.status_code} {s.reject_reason}"
        up = blob.upper()
        return (any(k in blob for k in _CANCEL_KO)
                or any(k in up for k in _CANCEL_EN))

    def _sell_fee(self, avg: int, fill_price: int, qty: int) -> int:
        """이 매도 회전의 총 비용(매수분 위탁수수료 + 매도분 위탁수수료·거래세). 순손익용.

        매수분 = 매입가*수량*위탁수수료율.
        매도분 = 체결가*수량*(위탁수수료율 + 매도 거래세율).
        기본(요율 0)이면 0 → 총손익과 동일.
        """
        buy_fee = avg * qty * self.commission_rate
        sell_fee = fill_price * qty * (self.commission_rate + self.sell_tax_rate)
        return round(buy_fee + sell_fee)

    # --- 커밋-온-필 (실제 체결값으로 상태 영속화) ---

    def _commit_fill(self, p: PendingOrder, s) -> None:
        """OrderStatus 실제 체결값으로 tranche/실현손익을 확정한다(접수값 아님).

        체결 커밋과 pending 제거를 단일 트랜잭션(commit_*_fill)으로 묶는다: 별개
        트랜잭션이면 그 사이 크래시/락으로 pending 이 남아 다음 스윕/재시작에서 같은
        주문이 재커밋되고, SELL 은 traded_at 이 달라져 실현손익이 이중집계된다(#5·#6·#8).
        """
        position = self.repo.load_position(p.stock_code)
        now = self._now()
        self._orderable_at = None   # 체결로 현금 변동 → 다음 매수 결정에서 재조회
        if p.side == "BUY":
            position.tranches[p.level] = Tranche(
                p.level, TrancheStatus.HOLDING, s.filled_qty, s.fill_price,
                now, p.ord_no)
            # 매수도 원장에 남긴다 — import 된 과거 BUY 행과 같은 모양(profit 0).
            # 리포트가 매수를 로그에서 세다가 로그 회전으로 놓쳤다(2026-09-29).
            bought = RealizedTrade(
                stock_code=p.stock_code, level=p.level, side="BUY", qty=s.filled_qty,
                price=s.fill_price, amount=s.fill_price * s.filled_qty,
                profit_money=0, profit_pct=0.0, traded_at=now, buy_key=p.ord_no)
            # 원장행+포지션+pending 제거 원자
            self.repo.commit_buy_fill(position, bought, p.ord_no)
            log.info("[%s] 매수 체결 확정 %d차 %d주 @%d (주문번호 %s)",
                     p.stock_code, p.level, s.filled_qty, s.fill_price, p.ord_no)
            return
        # SELL
        tranche = position.tranches[p.level]
        avg = tranche.avg_buy_price
        gross = (s.fill_price - avg) * s.filled_qty
        fee = self._sell_fee(avg, s.fill_price, s.filled_qty)
        profit = gross - fee                       # 순손익(매수·매도 수수료·세금 차감)
        cost = avg * s.filled_qty
        profit_pct = (profit / cost) * 100 if cost else 0.0
        realized = RealizedTrade(
            stock_code=p.stock_code, level=p.level, side="SELL", qty=s.filled_qty,
            price=s.fill_price, amount=s.fill_price * s.filled_qty,
            profit_money=profit, profit_pct=round(profit_pct, 2), traded_at=now,
            buy_key=tranche.buy_key or "")
        # 부분체결이면 **판 수량만** 차수에서 뺀다. 0 으로 만들면 남은 물량이 장부에서
        # 사라져 브로커에만 존재하는 미아가 된다(매수 미아의 반대 방향, 2026-08-27).
        remaining = max(0, (tranche.qty or 0) - s.filled_qty)
        tranche.qty = remaining
        tranche.status = (TrancheStatus.HOLDING if remaining > 0
                          else TrancheStatus.PENDING)
        # 실현손익 + 차수상태 + pending 제거를 단일 트랜잭션으로(원자성·재커밋 차단).
        self.repo.commit_sell_fill(position, realized, p.ord_no)
        log.info("[%s] 매도 체결 확정 %d차 %d주 @%d (실현 %+d원, %+.2f%%)",
                 p.stock_code, p.level, s.filled_qty, s.fill_price, profit,
                 round(profit_pct, 2))
