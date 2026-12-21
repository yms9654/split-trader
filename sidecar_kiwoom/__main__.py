"""키움 32bit 사이드카 기동. magic32 환경에서 실행.

  python -m sidecar_kiwoom            # 실 OCX
  python -m sidecar_kiwoom --fake     # FakeOcx(로그인/OCX 불필요)

.env 의 KIWOOM_OCX_SIDECAR_TOKEN/PORT/ACCOUNT 를 읽는다(없으면 토큰 무작위 생성).
"""
from __future__ import annotations

import os
import secrets
import sys

from .inflight import (
    InFlightTracker, StallWatch, default_marker_path, safe_print,
)
from .server import make_server


def _load_config() -> None:
    """설정을 환경에 로드 — my_magic.cfg 우선, .env 폴백(하위호환). best-effort.

    .env 는 AnySign(XecureWeb)이 전자봉투로 가로채 암호 창을 띄우므로 확장자를 바꿨다
    (2026-07-15). 사이드카는 cwd(레포 루트)에서 찾는다."""
    try:
        from dotenv import load_dotenv
    except Exception:
        return
    for name in ("my_magic.cfg", ".env"):
        if load_dotenv(name):
            return


_load_config()


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    token = os.environ.get("KIWOOM_OCX_SIDECAR_TOKEN") or secrets.token_urlsafe(16)
    port = int(os.environ.get("KIWOOM_OCX_SIDECAR_PORT", "8770"))
    account = os.environ.get("KIWOOM_OCX_ACCOUNT", "")
    if "--fake" in argv:
        from .fake_ocx import FakeOcx
        ocx = FakeOcx(prices={"005930": {"price": 309500, "name": "삼성전자",
                                          "base_price": 286000}})
    else:
        from .kiwoom_ocx_impl import RealOcx
        ocx = RealOcx(account=account)
        ocx.connect()
    # 처리 중 요청 추적 — 반행으로 강제종료돼도 무슨 호출에서 멎었는지 남긴다.
    # 기동 시 마커가 남아 있다 = 직전 프로세스가 그 요청 중에 죽었다는 뜻이다.
    tracker = InFlightTracker(default_marker_path())
    stuck = tracker.take_leftover()
    if stuck:
        safe_print(f"[sidecar_kiwoom] !! 직전 프로세스가 처리 중에 죽었다: {stuck}")
    StallWatch(tracker).start()
    srv = make_server(ocx, token, port=port, inflight=tracker)
    print(f"[sidecar_kiwoom] 127.0.0.1:{port} token={token} account={account}")
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
