"""사다리 백테스트 — 진동이 아니라 '완료된 회전'과 '묶인 자본'을 센다.

기존 `fitness.round_trips` 는 주가의 진동을 셌다. 그래서 내리꽂고 안 돌아오는 종목
(루닛)이 441회/년으로 1등이 됐다 — 실제로는 15회/년이고 9종목 중 유일한 손실 종목이다
(설계서 §5). 여기서는 실제 `levels` 사다리를 봉에 그대로 태워 체결된 매도를 센다.

핵심 구분: **하락 도중의 출렁임은 매도가 아니다.** 차수가 자기 매수가 +익절률에
도달해야만 매도로 계상되고, 도달하지 못한 차수는 '묶인 자본'으로 남는다.
"""
from __future__ import annotations

import pytest

from my_magic.ladder_sim import Bar, LadderSpec, simulate

# 실제 운용 사다리(levels 테이블 실측): 1차수는 기준점이라 하락폭 0
SPEC = LadderSpec(drops=(0.0, 2.0, 2.0, 2.0, 4.0, 4.0, 6.0, 6.0, 8.0, 8.0),
                  profits=(4.0, 2.0, 2.0, 2.0, 2.0, 2.0, 2.0, 2.0, 2.0, 2.0))


def bar(ts: str, low: float, high: float, open_: float | None = None,
        close: float | None = None) -> Bar:
    return Bar(ts=ts, open=open_ if open_ is not None else high, low=low, high=high,
               close=close if close is not None else high)


def flat(n: int, px: float, day: str = "20260101") -> list[Bar]:
    return [bar(f"{day}{i:06d}", px, px) for i in range(n)]


class TestLevelOneEntry:
    def test_enters_on_first_bar(self):
        r = simulate(flat(3, 100.0), SPEC)
        assert r.stuck_levels == 1          # 1차수만 보유
        assert r.sells == 0                  # 오르지 않았으니 매도 없음

    def test_sells_when_price_reaches_profit_target(self):
        """1차수 익절 4% — 100 에 사서 104 에 판다."""
        bars = [bar("20260101000000", 100, 100), bar("20260101000001", 104, 104)]
        r = simulate(bars, SPEC)
        assert r.sells == 1

    def test_does_not_sell_just_below_target(self):
        bars = [bar("20260101000000", 100, 100), bar("20260101000001", 103.9, 103.9)]
        assert simulate(bars, SPEC).sells == 0

    def test_reenters_after_selling(self):
        """1차수 매도 후 재매수 — 실제 운용 로직(자동 재매수)."""
        bars = [bar("20260101000000", 100, 100),
                bar("20260101000001", 104, 104),      # 매도 후 104 에 재진입
                bar("20260101000002", 108.2, 108.2)]  # 104×1.04=108.16 → 또 매도
        assert simulate(bars, SPEC).sells == 2


class TestLadderDescent:
    def test_lower_level_buys_after_cumulative_drop(self):
        """2차수는 1차수 대비 -2% 에서 산다."""
        bars = [bar("20260101000000", 100, 100), bar("20260101000001", 98, 98)]
        r = simulate(bars, SPEC)
        assert r.stuck_levels == 2

    def test_levels_buy_sequentially_not_skipping(self):
        """폭락으로 한 봉에 여러 차수 구간을 뚫어도 차수는 순서대로만 채워진다 —
        5차수를 2차수 없이 사는 상태는 실제 운용에 없다."""
        bars = [bar("20260101000000", 100, 100), bar("20260101000001", 50, 50)]
        r = simulate(bars, SPEC)
        assert r.stuck_levels == 2          # 한 봉에 한 차수씩

    def test_full_ladder_gets_stuck_on_sustained_decline(self):
        """계속 흘러내리면 10차수가 다 묶이고 매도는 0 — 루닛의 형태."""
        bars = [bar(f"20260101{i:06d}", 100 - i, 100 - i) for i in range(60)]
        r = simulate(bars, SPEC)
        assert r.stuck_levels == 10
        assert r.sells == 0

    def test_lower_level_sells_at_its_own_profit_target(self):
        """2차수는 자기 매수가(98) 기준 +2% ≈ 99.96 에 판다 — 1차수 매수가가 아니라.

        99.97 은 2차수 목표(99.96)는 넘고 1차수 목표(104)는 못 넘는 값이다. 경계값
        자체(99.96)를 쓰면 98×1.02=99.96000000000001 이라 부동소수점에 걸린다."""
        bars = [bar("20260101000000", 100, 100),
                bar("20260101000001", 98, 98),
                bar("20260101000002", 99.97, 99.97)]
        r = simulate(bars, SPEC)
        assert r.sells == 1                  # 2차수만 매도(1차수는 104 필요)


class TestDiscriminatesStuckFromCirculating:
    """이 도구가 존재하는 이유 — 같은 변동성이라도 도는 종목과 묶이는 종목을 갈라야 한다."""

    def test_oscillating_series_produces_many_sells_and_little_stuck(self):
        bars = []
        for cycle in range(20):
            bars.append(bar(f"202601{cycle:02d}000000", 100, 100))
            bars.append(bar(f"202601{cycle:02d}000001", 105, 105))
        r = simulate(bars, SPEC)
        assert r.sells >= 15
        assert r.stuck_levels <= 2

    def test_crash_and_stay_down_produces_few_sells_and_much_stuck(self):
        """같은 폭(±5%)으로 출렁이되 추세가 아래로 — 진동 카운터는 이걸 구분 못 한다."""
        bars, px = [], 100.0
        for i in range(60):
            bars.append(bar(f"202601{i // 20:02d}{i:04d}", px * 0.97, px))
            px *= 0.96
        r = simulate(bars, SPEC)
        assert r.sells <= 3
        assert r.stuck_levels >= 8


class TestAnnualisation:
    def test_sells_per_year_uses_distinct_trading_days(self):
        """봉 수가 아니라 실측 영업일로 연환산한다 — 정규장 78봉/연장 140봉이 섞이면
        어떤 고정 상수도 틀린다(설계서 §3)."""
        bars = [bar("20260101000000", 100, 100), bar("20260101000001", 104, 104),
                bar("20260102000000", 104, 104), bar("20260102000001", 109, 109)]
        r = simulate(bars, SPEC, trading_days_per_year=245)
        assert r.trading_days == 2
        assert r.sells == 2
        assert r.sells_per_year == pytest.approx(2 * 245 / 2)

    def test_zero_days_does_not_divide_by_zero(self):
        r = simulate([], SPEC)
        assert r.sells_per_year == 0.0
        assert r.trading_days == 0


class TestWindowRestriction:
    def test_since_filters_bars_before_the_cutoff(self):
        """비교 구간을 맞추기 위해 시작일을 자를 수 있어야 한다(설계서 §6.2)."""
        bars = [bar("20250101000000", 100, 100), bar("20250101000001", 104, 104),
                bar("20260101000000", 100, 100), bar("20260101000001", 104, 104)]
        assert simulate(bars, SPEC).sells == 2
        assert simulate(bars, SPEC, since="20260101").sells == 1
        assert simulate(bars, SPEC, since="20260101").trading_days == 1


class TestMatchesProductionSemantics:
    """시뮬은 실제 엔진(`engine/strategy.py`)과 같은 규칙으로 돌아야 한다.

    2026-08-23 발견: 두 군데가 달랐다.

    1) **1차수 재진입 조건.** 실제는 `deepest_holding() is None` — 보유 차수가 하나도
       없을 때만 1차수를 다시 산다(strategy.py:28-41). 하나라도 들고 있으면 `deepest+1`
       로 사다리를 아래로만 진행한다. 시뮬은 1차수가 비면 무조건 재매수해서 회전을
       과대평가했다.
    2) **매수 트리거 기준.** 실제는 `prev.avg_buy_price * (1 - drop_pct/100)` — **직전
       보유 차수의 실제 매수가** 기준이다(strategy.py:47). 시뮬은 고정 기준점에서
       누적 곱으로 계산해, 차수가 트리거보다 낮게 체결되면 이후 트리거가 어긋났다.
    """

    def test_level_one_target_is_the_highest_so_it_sells_last(self):
        """1차수는 매수가가 가장 높아 목표가도 가장 높다 — 하위 차수 목표는 전부
        그 아래다(2차수 P×0.98×1.02 = P×0.9996 < 1차수 P×1.04).

        따라서 **1차수가 팔릴 때는 이미 전량 청산**이다. '1차수만 팔리고 하위 차수가
        남는' 상태는 정상 사다리에서 나올 수 없다(실계좌 확인: 그 상태인 종목은
        익절률이 음수인 루닛의 역방향 청산 래더뿐)."""
        bars = [bar("20260101000000", 100, 100),      # 1차 @100
                bar("20260101000001", 98, 98),        # 2차 @98
                bar("20260101000002", 104, 104)]      # 104 ≥ 99.96 이므로 둘 다 매도
        r = simulate(bars, SPEC)
        assert r.sells == 2
        assert r.stuck_levels == 1                    # 전량 청산 후 1차수 재진입

    def test_lower_level_can_sell_alone_while_level_one_holds(self):
        """반대 방향은 가능하다 — 하위 차수만 팔리고 1차수는 남는다."""
        bars = [bar("20260101000000", 100, 100),      # 1차 @100 (목표 104)
                bar("20260101000001", 98, 98),        # 2차 @98  (목표 99.96)
                bar("20260101000002", 100, 100)]      # 2차만 매도
        r = simulate(bars, SPEC)
        assert r.sells == 1
        assert r.stuck_levels == 1                    # 1차수만 남는다

    def test_ladder_descends_from_the_deepest_held_level(self):
        """다음 매수 차수는 '보유 중인 가장 깊은 차수 + 1' 이다(strategy.py:42)."""
        bars = [bar("20260101000000", 100, 100),      # 1차 @100
                bar("20260101000001", 98, 98),        # 2차 @98
                bar("20260101000002", 96, 96)]        # 3차 진입(98×0.98=96.04)
        assert simulate(bars, SPEC).stuck_levels == 3

    def test_trigger_is_relative_to_previous_tranche_actual_price(self):
        """직전 차수가 트리거보다 낮게 체결되면 다음 트리거도 그만큼 내려간다.

        2차수가 90 에 체결됐으면 3차수 트리거는 90×0.98=88.2 이지, 최초 기준점
        100 에서 누적한 96.04 가 아니다."""
        bars = [bar("20260101000000", 100, 100),      # 1차 @100
                bar("20260101000001", 90, 90),        # 2차 — 저가 90 에 체결
                bar("20260101000002", 89, 89)]        # 88.2 미달 → 3차 진입 없음
        r = simulate(bars, SPEC)
        assert r.stuck_levels == 2

    def test_sell_fills_at_market_when_the_bar_gaps_above_target(self):
        """매도는 전부 시장가다(sell_order_type=MARKET). 목표를 훌쩍 넘겨 시작하면
        그 시세에 팔린다 — 목표가에 정확히 체결된다고 보면 이익을 과소평가한다."""
        bars = [bar("20260101000000", 100, 100),
                bar("20260101000001", 120, 120, open_=120)]   # 목표 104 를 갭으로 넘김
        r = simulate(bars, LadderSpec(drops=(0.0,), profits=(4.0,)))
        assert r.sells == 1
        assert r.realised == pytest.approx(0.20)      # 4% 가 아니라 20%

    def test_sell_fills_at_target_when_price_crosses_intrabar(self):
        """장중에 목표를 통과하면 목표가 체결 — 갭이 아닌 경우."""
        bars = [bar("20260101000000", 100, 100),
                bar("20260101000001", 100, 110, open_=100)]
        r = simulate(bars, LadderSpec(drops=(0.0,), profits=(4.0,)))
        assert r.realised == pytest.approx(0.04)

    def test_pullback_reference_is_the_liquidation_price_not_the_deepest_target(self):
        """전량청산 기준가는 **그 봉의 체결 시세**다.

        차수를 1→10 으로 훑으면 마지막에 처리되는 건 가장 깊은 차수이고 그 목표가가
        제일 낮다. 그 값을 기준으로 삼으면 재진입 문턱이 실제보다 훨씬 낮게 깔려
        시뮬이 40% 의 시간을 빈손으로 보냈다(2026-08-23 실측)."""
        bars = [bar("20260101000000", 100, 100),      # 1차 @100 (목표 104)
                bar("20260101000001", 98, 98),        # 2차 @98  (목표 99.96)
                bar("20260101000002", 104, 104),      # 둘 다 매도 → 전량청산
                bar("20260101000003", 102.5, 102.5)]  # 104×0.98=101.92 초과 → 대기
        r = simulate(bars, SPEC, reentry_pullback_pct=2.0)
        assert r.sells == 2
        assert r.stuck_levels == 0        # 깊은차수(99.96) 기준이었다면 진입했을 값
        # 99.96×0.98=97.96 이므로 102.5 는 그 기준으론 훨씬 위 → 어느 쪽이든 대기지만,
        # 아래 케이스가 두 기준을 가른다.

    def test_pullback_admits_reentry_just_below_the_liquidation_price(self):
        bars = [bar("20260101000000", 100, 100),
                bar("20260101000001", 98, 98),
                bar("20260101000002", 104, 104),      # 전량청산 @104
                bar("20260101000003", 101, 101)]      # 104×0.98=101.92 이하 → 재진입
        r = simulate(bars, SPEC, reentry_pullback_pct=2.0)
        assert r.stuck_levels == 1        # 깊은차수 기준(97.96)이었다면 아직 대기

    def test_reentry_pullback_delays_level_one(self):
        """완전 청산 후 마지막 청산가 대비 pullback% 이상 눌려야 재진입한다
        (운용값 reentry_pullback_pct=2.0, strategy.py:34-36)."""
        one = LadderSpec(drops=(0.0,), profits=(4.0,))
        bars = [bar("20260101000000", 100, 100),
                bar("20260101000001", 104, 104),      # 청산 @104
                bar("20260101000002", 103, 103),      # 104×0.98=101.9 초과 → 대기
                bar("20260101000003", 101, 101)]      # 101.9 이하 → 재진입
        r = simulate(bars, one, reentry_pullback_pct=2.0)
        assert r.stuck_levels == 1
        assert r.sells == 1

    def test_zero_pullback_reenters_immediately(self):
        one = LadderSpec(drops=(0.0,), profits=(4.0,))
        bars = [bar("20260101000000", 100, 100),
                bar("20260101000001", 104, 104),
                bar("20260101000002", 104, 104)]
        assert simulate(bars, one, reentry_pullback_pct=0.0).stuck_levels == 1


class TestReentryModes:
    """재진입 규칙 비교용(2026-09-30).

    현행 규칙은 **마지막 청산가**에 기준을 고정한다. 청산 뒤 주가가 계속 오르면
    2% 눌림이 영영 오지 않아 1차수가 재진입하지 못한다 — AMD·메타가 9/21 청산 뒤
    청산가 위에서 대기 중이다. 대안(추적 고점·최대 대기)을 같은 조건에서 비교하려면
    시뮬이 실제 엔진과 같은 방식으로 재진입해야 한다.
    """
    ONE = LadderSpec(drops=(0.0,), profits=(4.0,))

    def _exit_at_104(self):
        return [bar("20260101000000", 100, 100),   # 1차 @100
                bar("20260101000001", 104, 104)]   # 청산 @104 → 고정 기준 101.92

    def test_fixed_reenters_on_intraday_touch(self):
        """엔진은 틱마다 판단한다(strategy.py:35) — **장중에 기준가를 찍으면** 산다.
        시가만 보면 이런 날을 통째로 놓쳐 재진입이 과소 계산된다."""
        bars = self._exit_at_104() + [
            bar("20260101000002", 101.5, 103, open_=103, close=102)]
        r = simulate(bars, self.ONE, reentry_pullback_pct=2.0)
        assert r.stuck_levels == 1
        assert r.unrealised == pytest.approx(102 / 101.92 - 1)   # 기준가에 체결

    def test_fixed_reentry_fills_at_open_when_gapping_below(self):
        bars = self._exit_at_104() + [
            bar("20260101000002", 99, 100, open_=100, close=100)]
        r = simulate(bars, self.ONE, reentry_pullback_pct=2.0)
        assert r.unrealised == pytest.approx(0.0)                # 시가 100 에 체결

    def test_fixed_waits_while_low_stays_above(self):
        bars = self._exit_at_104() + [bar("20260101000002", 102, 103, open_=103)]
        assert simulate(bars, self.ONE, reentry_pullback_pct=2.0).stuck_levels == 0

    def test_no_reentry_on_the_exit_bar(self):
        """일봉에선 저가가 매도 전인지 후인지 모른다 — 같은 봉 저가로 되사지 않는다."""
        bars = [bar("20260101000000", 100, 100),
                bar("20260101000001", 100, 104, open_=100, close=103)]  # 장중 청산
        assert simulate(bars, self.ONE, reentry_pullback_pct=2.0).stuck_levels == 0

    def test_trailing_follows_new_highs(self):
        """청산 뒤 120 까지 오르면 고정 기준(101.92)은 영영 안 오지만,
        추적 기준은 120×0.98=117.6 에서 재진입한다."""
        bars = self._exit_at_104() + [
            bar("20260101000002", 110, 110),
            bar("20260101000003", 120, 120),
            bar("20260101000004", 117.5, 119, open_=119, close=118)]
        fixed = simulate(bars, self.ONE, reentry_pullback_pct=2.0)
        trail = simulate(bars, self.ONE, reentry_pullback_pct=2.0, reentry_mode="trailing")
        assert fixed.stuck_levels == 0
        assert trail.stuck_levels == 1
        assert trail.unrealised == pytest.approx(118 / 117.6 - 1)

    def test_trailing_peak_excludes_the_current_bar(self):
        """봉 안의 순서를 모르므로 이번 봉 고가는 **다음 봉부터** 기준에 넣는다."""
        bars = self._exit_at_104() + [
            bar("20260101000002", 110, 130, open_=110, close=127)]  # 고가 130, 저가 110
        # 기준이 이번 고가 130 이었다면 127.4 → 저가 110 이 닿아 재진입했을 것
        r = simulate(bars, self.ONE, reentry_pullback_pct=2.0, reentry_mode="trailing")
        assert r.stuck_levels == 0

    def test_max_wait_forces_reentry_at_open(self):
        bars = self._exit_at_104() + [bar(f"2026010100000{i}", 110, 110) for i in (2, 3, 4)]
        assert simulate(bars, self.ONE, reentry_pullback_pct=2.0,
                        reentry_max_wait=3).stuck_levels == 1
        assert simulate(bars, self.ONE, reentry_pullback_pct=2.0,
                        reentry_max_wait=4).stuck_levels == 0

    def test_unknown_mode_is_rejected(self):
        with pytest.raises(ValueError):
            simulate(flat(2, 100.0), self.ONE, reentry_mode="bogus")

    def test_reports_reentry_waits_and_idle_bars(self):
        """실제 운용 실측(설계서 §9.3: 재매수까지 중앙값 2영업일)과 대조하려면
        시뮬의 대기 분포가 필요하다. 청산 봉 끝부터 빈손으로 센다."""
        bars = self._exit_at_104() + [
            bar("20260101000002", 102, 103, open_=103),     # 대기
            bar("20260101000003", 101, 101)]                # 101.92 이하 → 재진입
        r = simulate(bars, self.ONE, reentry_pullback_pct=2.0)
        assert r.reentry_waits == (2,)
        assert r.idle_bars == 2

    def test_immediate_reentry_fills_at_the_exit_price_not_the_open(self):
        """시가 100 에서 출발해 장중 104 에 팔았다면, 즉시 재진입은 **104 근처**에서
        된다. 같은 봉 시가(100, 매도 전 가격)로 되사면 4% 를 공짜로 얻는다 — 이
        낙관 때문에 즉시 재진입이 백테스트 1위로 부풀었다(2026-09-30)."""
        bars = [bar("20260101000000", 100, 100),
                bar("20260101000001", 100, 104, open_=100, close=104)]  # 장중 청산 @104
        r = simulate(bars, self.ONE, reentry_pullback_pct=0.0)
        assert r.stuck_levels == 1
        assert r.unrealised == pytest.approx(0.0)       # 104 에 되사고 종가 104

    # --- 1차수 진입 필터(급등 시 보류) — 2026-09-30 비교용 ---

    def test_entry_block_delays_first_entry(self):
        """필터가 막는 동안은 1차수를 사지 않고, 풀리는 봉의 시가에 산다."""
        r = simulate(flat(3, 100.0), self.ONE, entry_block=lambda h: len(h) < 2)
        assert r.stuck_levels == 1
        assert r.idle_bars == 2

    def test_entry_block_holds_reentry_until_lifted(self):
        """즉시 재진입이라도 필터가 막으면 같은 봉에서 되사지 않고 기다린다."""
        bars = [bar("20260101000000", 100, 100),
                bar("20260101000001", 104, 104),      # 청산 — 이 봉에서 필터 막힘
                bar("20260101000002", 110, 110),      # 막힘
                bar("20260101000003", 110, 110)]      # 풀림 → 시가 110 에 진입
        r = simulate(bars, self.ONE, reentry_pullback_pct=0.0,
                     entry_block=lambda h: len(h) in (1, 2))
        assert r.stuck_levels == 1
        assert r.reentry_waits == (2,)
        assert r.unrealised == pytest.approx(0.0)

    def test_entry_block_sees_only_past_bars(self):
        """필터에는 **이번 봉 이전**의 봉만 넘긴다 — 미래를 보고 판단하면 안 된다."""
        calls = []
        simulate(flat(3, 100.0), self.ONE,
                 entry_block=lambda h: calls.append([b.ts for b in h]) or False)
        assert calls[0] == []                  # 첫 봉에서 부를 땐 과거가 없다

    def test_immediate_reentry_waits_zero(self):
        bars = self._exit_at_104() + [bar("20260101000002", 104, 104)]
        r = simulate(bars, self.ONE, reentry_pullback_pct=0.0)
        assert r.reentry_waits[0] == 0
        assert r.idle_bars == 0


class TestCapitalAccounting:
    """매도 건수만으로는 '도는 것'과 '물려가며 도는 것'이 구분되지 않는다.

    루닛은 10차수를 전부 물린 채 182회/년을 돌았다(설계서 §6.3). 회전은 하되
    가라앉는다. 자본 1단위/차수로 정규화해 실현·평가손익과 평균 투입자본을 센다.
    """

    def test_realised_profit_accrues_per_sell(self):
        """1차수 익절 4% → 자본 1단위 기준 0.04."""
        bars = [bar("20260101000000", 100, 100), bar("20260101000001", 104, 104)]
        r = simulate(bars, SPEC)
        assert r.realised == pytest.approx(0.04)

    def test_realised_accumulates_over_repeated_round_trips(self):
        """두 번 회전하면 실현이익도 두 배. 마지막 봉은 시가를 목표 아래(104)에 두어
        장중 통과 체결(=목표가)로 만든다 — 갭상승이면 시장가라 4% 를 넘겨 잡힌다."""
        bars = [bar("20260101000000", 100, 100),
                bar("20260101000001", 104, 104),                  # 104 에 매도·재진입
                bar("20260101000002", 104, 108.2, open_=104)]     # 목표 108.16 통과
        assert simulate(bars, SPEC).realised == pytest.approx(0.08)

    def test_unrealised_marks_stuck_levels_to_last_close(self):
        """100 에 물린 채 끝나고 종가가 50 이면 평가손익 -0.5.

        1차수짜리 사다리를 쓴다 — 표준 사다리로 50 까지 떨구면 하위 차수도 함께
        물려서 평가손익 계산 자체를 격리해 볼 수 없다."""
        one = LadderSpec(drops=(0.0,), profits=(4.0,))
        bars = [bar("20260101000000", 100, 100),
                bar("20260101000001", 50, 50, close=50)]
        r = simulate(bars, one)
        assert r.stuck_levels == 1
        assert r.unrealised == pytest.approx(-0.5)

    def test_unrealised_sums_across_multiple_stuck_levels(self):
        """1·2차수가 함께 물린 경우. 2차수는 트리거(98)에 체결된다 — 시가가 98 이라
        갭하락이 아니고, 장중 저가 50 은 체결가가 아니다."""
        bars = [bar("20260101000000", 100, 100),
                bar("20260101000001", 50, 98, open_=98, close=50)]
        r = simulate(bars, SPEC)
        assert r.stuck_levels == 2
        assert r.unrealised == pytest.approx((50 / 100 - 1) + (50 / 98 - 1))

    def test_gap_down_fills_below_the_trigger(self):
        """트리거(98)를 뚫고 90 에 시작하면 90 에 체결된다 — 지정가 이하 체결."""
        bars = [bar("20260101000000", 100, 100),
                bar("20260101000001", 90, 90, close=90)]
        r = simulate(bars, SPEC)
        assert r.stuck_levels == 2
        assert r.unrealised == pytest.approx((90 / 100 - 1) + 0.0)

    def test_unrealised_is_zero_when_nothing_stuck(self):
        """모든 차수가 정리된 채 끝나는 경우 — 평가손익은 0 이어야 한다."""
        bars = [bar("20260101000000", 100, 100), bar("20260101000001", 104, 104)]
        # 마지막 봉에서 1차수가 재진입하므로 완전히 빈 상태를 만들려면 확인만 한다
        assert simulate(bars, SPEC).unrealised == pytest.approx(0.0)

    def test_avg_committed_is_mean_held_levels_per_bar(self):
        """3봉 동안 보유 차수가 1,1,2 였으면 평균 투입자본은 4/3 단위."""
        bars = [bar("20260101000000", 100, 100),
                bar("20260101000001", 100, 100),
                bar("20260101000002", 98, 98)]
        assert simulate(bars, SPEC).avg_committed == pytest.approx(4 / 3)

    def test_return_per_year_normalises_by_capital_and_days(self):
        bars = [bar("20260101000000", 100, 100), bar("20260101000001", 104, 104)]
        r = simulate(bars, SPEC, trading_days_per_year=245)
        expected = (r.realised + r.unrealised) / r.avg_committed * 245 / r.trading_days
        assert r.return_pct_per_year == pytest.approx(expected * 100)

    def test_circulating_stock_beats_sinking_stock_on_return(self):
        """이 지표가 존재하는 이유 — 매도 건수가 비슷해도 가라앉으면 수익률이 음수다."""
        osc = []
        for i in range(30):
            osc.append(bar(f"202601{i:02d}000000", 100, 100))
            osc.append(bar(f"202601{i:02d}000001", 105, 105))
        sink, px = [], 100.0
        for i in range(60):
            sink.append(bar(f"202601{i // 20:02d}{i:04d}", px * 0.97, px, close=px * 0.97))
            px *= 0.96
        assert simulate(osc, SPEC).return_pct_per_year > 0
        assert simulate(sink, SPEC).return_pct_per_year < 0

    def test_no_bars_gives_zero_return_without_dividing_by_zero(self):
        r = simulate([], SPEC)
        assert r.return_pct_per_year == 0.0
        assert r.avg_committed == 0.0


class TestWindowUntil:
    """구간 밖 검증(out-of-sample)을 하려면 끝도 자를 수 있어야 한다.

    2026-08-20 실측: 단일 구간 순위는 국면에 종속적이다. 앞구간/뒷구간으로 갈라
    재보니 순위상관 rho=+0.121, 앞구간 상위30 중 뒷구간 상위30 에 남은 종목 0/30
    이었다(설계서 §7). 그 검정을 하려면 since 만으로는 부족하다.
    """

    def test_until_excludes_bars_on_and_after_the_cutoff(self):
        bars = [bar("20250101000000", 100, 100), bar("20250101000001", 104, 104),
                bar("20260101000000", 100, 100), bar("20260101000001", 104, 104)]
        assert simulate(bars, SPEC, until="20260101").sells == 1
        assert simulate(bars, SPEC, until="20260101").trading_days == 1

    def test_since_and_until_bound_both_ends(self):
        bars = [bar("20240101000000", 100, 100), bar("20240101000001", 104, 104),
                bar("20250101000000", 100, 100), bar("20250101000001", 104, 104),
                bar("20260101000000", 100, 100), bar("20260101000001", 104, 104)]
        r = simulate(bars, SPEC, since="20250101", until="20260101")
        assert r.trading_days == 1
        assert r.sells == 1

    def test_no_until_keeps_everything(self):
        bars = [bar("20250101000000", 100, 100), bar("20250101000001", 104, 104)]
        assert simulate(bars, SPEC).trading_days == 1

    def test_empty_window_is_not_an_error(self):
        bars = [bar("20260101000000", 100, 100)]
        r = simulate(bars, SPEC, until="20250101")
        assert r.bars == 0 and r.return_pct_per_year == 0.0


class TestSpecValidation:
    def test_rejects_mismatched_lengths(self):
        with pytest.raises(ValueError, match="길이"):
            LadderSpec(drops=(0.0, 2.0), profits=(4.0,))

    def test_rejects_empty(self):
        with pytest.raises(ValueError, match="비어"):
            LadderSpec(drops=(), profits=())
