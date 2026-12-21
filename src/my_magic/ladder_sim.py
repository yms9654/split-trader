"""사다리 백테스트 — 매직스플릿 분할매매를 봉 시계열에 그대로 태운다.

`fitness.round_trips` 는 **주가의 진동**을 셌다. 내리꽂고 안 돌아오는 종목은 하락
도중의 출렁임이 전부 회전으로 계상돼, 루닛이 441회/년으로 1등이 됐다(실제 15회/년,
9종목 중 유일한 손실). 검증 게이트에서 rho=+0.133 으로 기각됐다(설계서 §5).

여기서는 진동 대신 **체결된 매도**를 센다. 차수가 자기 매수가 +익절률에 도달해야만
매도로 계상되고, 도달하지 못한 차수는 `stuck_levels`(묶인 자본)로 남는다. 이 둘이
"도는 종목"과 "묶이는 종목"을 가르는 지표다.

모델링 규칙 (실제 운용과 맞춘 것):
  - 1차수는 비어 있으면 즉시 진입하고, 그 매수가가 사다리 기준점(anchor)이 된다.
    매도되면 다음 봉에서 재진입한다(자동 재매수). 재진입가가 새 기준점이다.
  - k차수 매수 트리거 = 기준점에 누적 하락률을 곱한 값. **차수는 순서대로만** 채운다
    (k-1 차수를 보유해야 k차수를 산다) — 5차수를 2차수 없이 사는 상태는 실제에 없다.
  - 매도는 자기 매수가 × (1 + 익절률). 1차수 매수가가 아니라 **차수별 매수가** 기준.
  - 한 봉 안에서는 매도를 먼저 처리한다(같은 봉에 사서 파는 낙관 금지).
  - 한 봉에 한 차수만 매수한다 — 폭락 봉 하나로 사다리 전체를 채우면 실제보다
    훨씬 유리하게 나온다.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable, NamedTuple, Sequence


class Bar(NamedTuple):
    ts: str          # YYYYMMDDHHMMSS (일봉이면 YYYYMMDD)
    open: float
    low: float
    high: float
    close: float     # 표본 끝 묶인 차수의 평가손익 기준
    volume: float = 0.0   # 유동성 지표(거래대금)용. 시뮬 자체는 쓰지 않는다.


@dataclass(frozen=True)
class LadderSpec:
    """차수별 하락폭·익절률(%). drops[0] 은 기준점이라 사용하지 않는다."""

    drops: tuple[float, ...]
    profits: tuple[float, ...]

    def __post_init__(self) -> None:
        if not self.drops or not self.profits:
            raise ValueError("사다리가 비어 있습니다")
        if len(self.drops) != len(self.profits):
            raise ValueError(
                f"drops/profits 길이가 다릅니다: {len(self.drops)} != {len(self.profits)}")

    @property
    def levels(self) -> int:
        return len(self.drops)


@dataclass(frozen=True)
class LadderResult:
    """자본은 **차수당 1단위**로 정규화한다 — 종목 가격대와 무관하게 비교하기 위해."""

    sells: int                 # 체결된 매도 건수
    stuck_levels: int          # 표본 끝에 남아 있는 보유 차수
    bars: int
    trading_days: int
    sells_per_year: float
    realised: float            # Σ 매도 차수의 익절률/100
    unrealised: float          # Σ 묶인 차수의 (마지막 종가/매수가 − 1)
    avg_committed: float       # 봉별 보유 차수 수의 평균 = 평균 투입자본
    return_pct_per_year: float  # (실현+평가)/평균투입자본 연환산, %
    # 재진입 규칙 검증용 — 실제 운용 실측(설계서 §9.3: 중앙값 2영업일)과 대조한다.
    idle_bars: int = 0                     # 봉 끝에 보유 차수가 0 이었던 봉 수
    reentry_waits: tuple[int, ...] = ()    # 전량청산 뒤 재진입까지 걸린 봉 수


_REENTRY_MODES = ("fixed", "trailing")


def simulate(bars: Iterable[Bar], spec: LadderSpec, *,
             since: str = "", until: str = "", reentry_pullback_pct: float = 0.0,
             reentry_mode: str = "fixed", reentry_max_wait: int = 0,
             entry_block: Callable[[Sequence["Bar"]], bool] | None = None,
             trading_days_per_year: int = 245) -> LadderResult:
    """봉 시계열에 사다리를 태워 매도 건수와 묶인 차수를 센다.

    since: "YYYYMMDD" 이전 봉을 버린다. 실제 매매 이력과 비교 구간을 맞출 때 쓴다.
    until: "YYYYMMDD" **이상**인 봉을 버린다(그 날짜 자체를 포함하지 않는다).
           구간 밖 검증(앞구간/뒷구간 분할)에 쓴다 — 단일 구간 순위는 국면에
           종속적이다(설계서 §7).
    reentry_pullback_pct: 완전 청산 후 기준가 대비 이만큼 눌려야 1차수를
           재진입한다(운용값 2.0). 0이면 즉시 재진입.
    reentry_mode: 기준가. "fixed"(운용값) = 마지막 청산가, "trailing" = 청산 이후
           최고가. 고정 기준은 청산 뒤 계속 오르면 영영 재진입하지 못한다.
    reentry_max_wait: 청산 뒤 이 봉 수만큼 기다려도 못 들어가면 시가에 재진입한다.
           0이면 상한 없음.
    entry_block: 1차수를 사려는 봉에서 **그 이전 봉 목록**을 받아 True 면 매수를
           보류한다(급등 필터 비교용). 이번 봉은 넘기지 않는다 — 미래를 보면 안 된다.
           since 이전 봉도 과거로는 넘긴다(실제 앱은 그 가격을 알고 있다).

    눌림목 재진입은 **장중 저가가 기준가에 닿으면** 체결한다(기준가와 시가 중 낮은
    값). 엔진은 틱마다 판단하므로(strategy.py:35) 시가만 보면 재진입이 과소 계산된다.
    청산한 **같은 봉**에서는 재진입하지 않는다 — 저가가 매도 전인지 후인지 모른다.
    """
    if reentry_mode not in _REENTRY_MODES:
        raise ValueError(f"reentry_mode 는 {_REENTRY_MODES} 중 하나: {reentry_mode!r}")
    pullback = reentry_pullback_pct
    n = spec.levels
    buy_px: list[float | None] = [None] * n
    last_exit: float | None = None      # 완전 청산 시각의 매도가(눌림목 재진입 기준)
    peak: float | None = None           # 청산 이후 최고가(추적 기준). 이번 봉은 제외
    waited = 0                          # 청산 뒤 재진입하지 못하고 보낸 봉 수
    waits: list[int] = []
    idle = 0
    hist: list[Bar] = []                # entry_block 에 넘길 과거 봉(이번 봉 제외)
    sells = 0
    days: set[str] = set()
    seen = 0
    realised = 0.0
    committed_sum = 0
    last_close = 0.0

    for b in bars:
        if since and b.ts[:8] < since:
            hist.append(b)
            continue
        if until and b.ts[:8] >= until:
            continue
        seen += 1
        days.add(b.ts[:8])
        last_close = b.close

        # 1) 매도 먼저 — 같은 봉에서 사고 파는 낙관을 막는다.
        #    매도는 전부 시장가(sell_order_type=MARKET)라 목표가가 아니라 **그 순간
        #    시세**에 체결된다. 갭으로 목표를 넘겨 시작하면 시가에 팔린다 — 목표가로만
        #    계산하면 이익을 과소평가한다.
        fills: list[float] = []
        exited_now = False
        for k in range(n):
            px = buy_px[k]
            if px is None:
                continue
            target = px * (1 + spec.profits[k] / 100)
            if b.high < target:
                continue
            fill = b.open if b.open >= target else target
            buy_px[k] = None
            sells += 1
            realised += fill / px - 1
            fills.append(fill)
            if all(p is None for p in buy_px):
                # 전량청산 기준가는 **그 봉의 체결 시세**다. 차수를 1→10 으로 훑으면
                # 마지막에 처리되는 건 가장 깊은 차수이고 목표가가 제일 낮다 — 그 값을
                # 쓰면 재진입 문턱이 실제보다 훨씬 낮게 깔린다(2026-08-23 실측: 시뮬이
                # 40% 의 시간을 빈손으로 보냈다).
                last_exit = max(fills)
                peak = last_exit
                waited = 0
                exited_now = True

        # 2) 매수 — 실제 엔진(strategy.py:28-53)과 같은 규칙
        held = [k for k in range(n) if buy_px[k] is not None]
        if not held:
            # 보유 차수가 하나도 없을 때만 1차수 진입. 1차수만 팔리고 하위 차수를
            # 들고 있으면 재진입하지 않는다 — 사다리는 아래로만 간다.
            blocked = entry_block is not None and bool(entry_block(hist))
            if pullback <= 0 or last_exit is None:
                if last_exit is not None and not exited_now:
                    waited += 1
                if not blocked:
                    # 즉시 진입. 방금 청산한 봉이면 **청산 체결가**에 되산다 — 같은 봉
                    # 시가는 매도 전 가격이라 그대로 쓰면 익절폭만큼 공짜 이익이 생긴다.
                    buy_px[0] = last_exit if exited_now else b.open
                    if last_exit is not None:
                        waits.append(0 if exited_now else waited)
            elif not exited_now:
                ref = peak if reentry_mode == "trailing" else last_exit
                threshold = ref * (1 - pullback / 100)
                waited += 1
                if not blocked and b.low <= threshold:
                    buy_px[0] = min(threshold, b.open)
                    waits.append(waited)
                elif not blocked and reentry_max_wait and waited >= reentry_max_wait:
                    buy_px[0] = b.open
                    waits.append(waited)
                else:
                    # 이번 봉 고가는 다음 봉부터 기준에 넣는다(봉 안의 순서를 모른다).
                    peak = max(peak, b.high)
        else:
            # 직전 **보유** 차수의 실제 매수가 기준으로 다음 차수 트리거를 잡는다.
            deepest = held[-1]
            nxt = deepest + 1
            if nxt < n:
                trigger = buy_px[deepest] * (1 - spec.drops[nxt] / 100)
                if b.low <= trigger:
                    # 트리거를 뚫고 시작(갭하락)하면 그 가격에 체결된다 — 지정가
                    # 매수는 지정가 **이하**로 체결되기 때문. 그렇지 않으면 지정가에
                    # 체결. 실제 엔진은 체결가를 기록하므로(trader.py:440) 다음 차수
                    # 트리거도 그 체결가 기준으로 내려간다.
                    buy_px[nxt] = min(trigger, b.open)

        # 4) 이 봉이 끝난 시점의 투입자본(보유 차수 수)을 적립한다
        holding_now = sum(1 for p in buy_px if p is not None)
        committed_sum += holding_now
        idle += holding_now == 0
        hist.append(b)

    stuck = sum(1 for p in buy_px if p is not None)
    n_days = len(days)
    per_year = (sells * trading_days_per_year / n_days) if n_days else 0.0
    unrealised = sum(last_close / p - 1 for p in buy_px if p is not None)
    avg_committed = committed_sum / seen if seen else 0.0
    if avg_committed and n_days:
        ret = (realised + unrealised) / avg_committed * trading_days_per_year / n_days
    else:
        ret = 0.0
    return LadderResult(sells=sells, stuck_levels=stuck, bars=seen,
                        trading_days=n_days, sells_per_year=per_year,
                        realised=realised, unrealised=unrealised,
                        avg_committed=avg_committed, return_pct_per_year=ret * 100,
                        idle_bars=idle, reentry_waits=tuple(waits))
