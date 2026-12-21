"""키움 실시간 WebSocket (체결가 0B)."""
from __future__ import annotations

import json
import logging
from typing import AsyncIterator, Awaitable, Callable

from ..broker.models import Tick  # re-export: 공용 broker.models 로 승격됨(호환 유지)
from ..config.settings import Settings
from .client import _to_int

__all__ = ["Tick", "RealtimeClient"]

log = logging.getLogger("my_magic.realtime")

# 0B(주식체결) FID 10 = 현재가
_FID_PRICE = "10"


async def _default_connect(url: str):
    import websockets
    return await websockets.connect(url)


class RealtimeClient:
    def __init__(self, settings: Settings, *,
                 token_provider: Callable[[], str],
                 connect: Callable[[str], Awaitable] = _default_connect):
        self.settings = settings
        self._token_provider = token_provider
        self._connect = connect

    async def stream(self, codes: list[str]) -> AsyncIterator[Tick]:
        ws = await self._connect(self.settings.ws_url)
        await ws.send(json.dumps({"trnm": "LOGIN", "token": self._token_provider()}))
        await ws.send(json.dumps({
            "trnm": "REG", "grp_no": "1", "refresh": "1",
            "data": [{"item": list(codes), "type": ["0B"]}],
        }))
        log.info("WS 연결·구독 완료: %d종목 체결가(0B) 구독", len(codes))
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except (ValueError, TypeError):
                    log.warning("실시간 프레임 파싱 실패, 건너뜀")
                    continue
                trnm = msg.get("trnm")
                if trnm == "PING":
                    await ws.send(raw)        # PONG (그대로 echo)
                    continue
                if trnm == "REAL":
                    for d in msg.get("data", []):
                        if d.get("type") != "0B":
                            continue
                        code = d.get("item")
                        if not code:
                            continue
                        # 가격은 하락 부호가 붙어 와도 양수 크기로 사용
                        price = abs(_to_int(d.get("values", {}).get(_FID_PRICE, 0)))
                        yield Tick(code, price)
        finally:
            await ws.close()
