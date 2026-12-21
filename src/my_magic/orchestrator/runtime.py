"""실시간 tick을 트레이더로 흘려보내는 async 런타임."""
from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable

log = logging.getLogger("my_magic.runtime")


async def run_stream(realtime, trader, codes: list[str], *,
                     on_decision: Callable | None = None,
                     on_tick: Callable | None = None) -> None:
    """realtime.stream(codes)의 각 tick을 처리한다.

    on_tick(code, price): 모든 tick마다 항상 호출(시세 캐시 갱신용, 매매와 무관).
    trader.on_tick: 매매 실행(트레이더 내부 active/dry/kill 게이트가 판단).
    스트림이 끝나면(테스트의 유한 스트림 또는 연결 종료) 반환한다.
    """
    async for tick in realtime.stream(codes):
        if on_tick is not None:
            try:
                on_tick(tick.stock_code, tick.price)   # 시세 갱신은 항상
            except Exception:
                log.exception("시세 갱신 실패: %s @ %s", tick.stock_code, tick.price)
        try:
            executed = trader.on_tick(tick.stock_code, tick.price)
        except Exception:  # 한 종목 처리 실패가 전체 루프를 멈추지 않도록
            log.exception("tick 처리 실패: %s @ %s", tick.stock_code, tick.price)
            continue
        if executed and on_decision:
            on_decision(tick.stock_code, executed)


async def run_supervised(realtime, trader, codes: list[str], *,
                         sleep: Callable[[float], Awaitable] = asyncio.sleep,
                         backoff: float = 1.0, max_backoff: float = 30.0,
                         alert_after: int = 5,
                         on_decision: Callable | None = None,
                         on_tick: Callable | None = None) -> None:
    """연결이 끊기면 지수 백오프로 재연결하며 매매를 이어간다(영구 중단 없음).

    장시간 무인 운용 중 브로커/사이드카 순단(수 초~수 분)에 매매가 죽지 않도록,
    한계 도달 시에도 멈추지 않고 계속 재시도한다. 성공 tick 을 받으면 실패 카운트·
    백오프를 리셋한다(산발적 blip 누적 방지). 연속 실패가 alert_after 에 도달하면
    딱 한 번 ERROR 로 경고(텔레그램)하고, 재연결되면 복구를 INFO 로 알린다. 재시도
    대기 로그는 INFO 라 텔레그램(WARNING+) 을 도배하지 않는다. 스트림이 정상 종료
    하면 반환한다. CancelledError 는 그대로 전파(정지 버튼).
    """
    failures = 0
    delay = backoff
    alerted = False

    def _tick(code, price):
        nonlocal failures, delay, alerted
        failures = 0                 # 진전(tick) → 일시적 순단 리셋
        delay = backoff
        if alerted:
            alerted = False
            log.info("실시간 연결 복구 — 매매 재개(연속 실패 카운트 리셋)")
        if on_tick is not None:
            on_tick(code, price)

    while True:
        try:
            await run_stream(realtime, trader, codes,
                             on_decision=on_decision, on_tick=_tick)
            return
        except asyncio.CancelledError:
            raise
        except Exception as e:
            failures += 1
            # 예외 사유를 로그에 남긴다. 예전엔 이걸 삼켜서(제네릭 메시지만) 6시간
            # 재연결 실패의 원인을 로그만으로 알 수 없었다(2026-07-10 사이드카 반행).
            reason = f"{type(e).__name__}: {e}"
            if failures == alert_after:
                alerted = True
                # 한계 도달 시 딱 한 번 전체 트레이스백까지(exc_info) — 텔레그램 1회.
                log.error("실시간 연결 %d회 연속 실패 — 재연결 계속 시도 중"
                          "(매매 중단 아님, 사이드카/네트워크 확인 필요). 원인: %s",
                          failures, reason, exc_info=True)
            else:
                log.info("실시간 연결 오류(연속 %d회) 원인=%s, %.0fs 후 재연결",
                         failures, reason, delay)
            await sleep(delay)
            delay = min(delay * 2, max_backoff)
