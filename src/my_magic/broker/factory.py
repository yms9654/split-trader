"""브로커 팩토리: kind 에 따라 (client, realtime) 쌍을 조립한다.

키움/하나 클라이언트는 동일 시그니처(current_price/balance/place_*/cancel/close)를
가지며, 실시간 소스도 동일 계약(stream(codes) -> async Tick)을 만족한다.
컨트롤러는 이 팩토리로만 브로커를 얻어 증권사 세부에서 분리된다.

import 는 순환 회피를 위해 함수 내부 지연 import 를 사용한다.
"""
from __future__ import annotations


def build_broker(kind: str, *, kiwoom_settings=None, hana_settings=None,
                 kiwoom_ocx_settings=None, venue_fn=None):
    """브로커 종류에 맞는 (client, realtime) 튜플을 반환한다.

    kind == 'kiwoom': KiwoomClient + RealtimeClient(token_provider=client._tokens).
    kind == 'hana':   HanaClient + PollingRealtimeClient(client, poll_interval).
    그 외 kind 는 ValueError.

    client._tokens 접근(키움 전용)은 반드시 이 함수 내부에서만 이뤄진다.
    """
    if kind == "kiwoom":
        from ..kiwoom.client import KiwoomClient
        from ..kiwoom.realtime import RealtimeClient

        client = KiwoomClient(kiwoom_settings)
        realtime = RealtimeClient(
            kiwoom_settings,
            token_provider=lambda: client._tokens.get().value,
        )
        return client, realtime

    if kind == "hana":
        from ..hana.client import HanaClient
        from ..hana.realtime import PollingRealtimeClient

        client = HanaClient(hana_settings.sidecar_url, hana_settings.token)
        realtime = PollingRealtimeClient(client, hana_settings.poll_interval)
        return client, realtime

    if kind == "kiwoom_ocx":
        from ..kiwoom_ocx.client import KiwoomOcxClient
        from ..hana.realtime import PollingRealtimeClient

        # venue_fn: 주문 시점의 거래소 라우팅(KRX/SOR/NXT). None 이면 사이드카 기본(KRX).
        client = KiwoomOcxClient(kiwoom_ocx_settings.sidecar_url,
                                 kiwoom_ocx_settings.token, venue_fn=venue_fn)
        realtime = PollingRealtimeClient(client, kiwoom_ocx_settings.poll_interval)
        return client, realtime

    raise ValueError(f"알 수 없는 브로커 종류: {kind!r} (kiwoom|hana)")
