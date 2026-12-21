"""시나리오 실행기 + 텍스트 리포트 (스펙 §4.6).

각 시나리오를 :memory: repo + SimBroker/SimRealtime + 실제 Trader 로 구동하고
결과를 측정한다. 프로덕션 파이프라인(engine/orchestrator/store)을 그대로 재생하며,
증권사만 SimBroker 로 갈아끼운다.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

from ..orchestrator.runtime import run_stream
from ..orchestrator.trader import Trader
from ..store.db import connect
from ..store.repository import Repository
from .broker import SimBroker, SimRealtime
from .market import SimMarket
from .scenarios import PriceScenario, library


@dataclass
class ScenarioResult:
    name: str
    holding_levels: list[int]   # 종료 DB 보유 차수
    realized: int               # 실현손익 합
    buy_fills: int              # 브로커 실제 매수 체결
    sell_fills: int             # 브로커 실제 매도 체결
    resting: int                # 미체결 잔류
    broker_qty: int             # 브로커 실제 보유 수량
    xfail: bool                 # 알려진 체결확인 갭 시나리오


def _seed_market(market: SimMarket, position) -> None:
    """시작 보유(initial_position)를 브로커 잔고에 시드."""
    for t in position.tranches.values():
        if t.qty > 0:
            market.seed(position.stock_code, t.qty, t.avg_buy_price)


def run_scenario(sc: PriceScenario) -> ScenarioResult:
    """한 시나리오를 실제 파이프라인으로 구동하고 결과를 측정한다."""
    repo = Repository(connect(":memory:"))
    repo.save_stock_config(sc.config)
    repo.save_position(sc.initial_position)

    market = SimMarket(list(sc.ticks), sc.stock_code)
    _seed_market(market, sc.initial_position)
    broker = SimBroker(market)
    realtime = SimRealtime(market)
    # confirm_interval=0.0: 매 tick 체결 스윕(유한 시뮬은 실시간 쓰로틀이 무의미).
    trader = Trader(repo, broker, dry_run=False, active=True, confirm_interval=0.0)

    asyncio.run(run_stream(realtime, trader, [sc.stock_code]))
    # 최종 드레인: 마지막 tick 에 접수된 주문은 뒤따르는 스윕이 없으므로 여기서
    # 한 번 더 체결확인한다(실계좌는 이후 tick 이 계속 와 자연히 확정되는 경로).
    trader.confirm_fills()

    pos = repo.load_position(sc.stock_code)
    realized = repo.realized_summary().get(sc.stock_code, 0)
    broker_qty = sum(h.qty for h in broker.balance() if h.stock_code == sc.stock_code)
    return ScenarioResult(
        name=sc.name,
        holding_levels=pos.holding_levels(),
        realized=realized,
        buy_fills=market.buy_fill_count(),
        sell_fills=market.sell_fill_count(),
        resting=len(market.resting_orders()),
        broker_qty=broker_qty,
        xfail=sc.xfail,
    )


def matches_expect(sc: PriceScenario, res: ScenarioResult) -> bool:
    e = sc.expect
    return (res.holding_levels == e.holding_levels
            and res.realized == e.realized_total
            and res.buy_fills == e.buy_fills
            and res.sell_fills == e.sell_fills
            and res.resting == e.resting
            and res.broker_qty == e.broker_qty)


def _fmt(n: int) -> str:
    return f"{n:+,}"


def format_report(pairs: list[tuple[PriceScenario, ScenarioResult]]) -> str:
    lines = ["=== 가격 시나리오 시뮬레이션 ==="]
    for sc, r in pairs:
        ok = matches_expect(sc, r)
        if sc.xfail:
            status = "[GAP] 체결확인 갭 (DB!=브로커)" if not ok else "[XPASS] 체결확인 구현됨"
        else:
            status = "[OK] 기대일치" if ok else "[FAIL] 불일치"
        lines.append(
            f"{r.name:<16} 매수 {r.buy_fills} · 매도 {r.sell_fills} · "
            f"실현 {_fmt(r.realized)} · 보유(DB) {r.holding_levels} · "
            f"브로커수량 {r.broker_qty} · 미체결 {r.resting}   {status}"
        )
    return "\n".join(lines)


def run_all() -> str:
    """전 시나리오를 실행하고 사람이 읽는 리포트 문자열을 반환한다.

    시나리오별 예외를 격리한다: 한 시나리오가 실패해도 CLI 리포트 전체가
    트레이스백으로 죽지 않도록, 실패는 눈에 보이는 [ERROR] 줄로 남기고
    나머지 시나리오 결과는 그대로 출력한다(스펙 §4.6). 실패를 삼키지 않고 드러낸다.
    """
    pairs: list[tuple[PriceScenario, ScenarioResult]] = []
    errors: list[str] = []
    for sc in library():
        try:
            pairs.append((sc, run_scenario(sc)))
        except Exception as exc:  # noqa: BLE001 — 리포트 견고성: 한 건 실패가 전체를 죽이지 않게
            errors.append(f"{sc.name:<16} [ERROR] 실행 실패: {exc!r}")
    report = format_report(pairs)
    if errors:
        report += "\n" + "\n".join(errors)
    return report
