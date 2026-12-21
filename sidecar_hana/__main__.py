"""사이드카 실행 진입점.

  python -m sidecar_hana [--fake]

env:
  HANA_SIDECAR_TOKEN  공유 토큰(미설정 시 무작위 생성 후 콘솔 출력)
  HANA_SIDECAR_HOST   바인딩 호스트(기본 127.0.0.1)
  HANA_SIDECAR_PORT   바인딩 포트(기본 8899, 0 이면 OS 할당)

--fake 는 FakeOcx(인메모리)로, 아니면 RealOcx(32bit OCX)로 기동한다.
"""
from __future__ import annotations

import argparse
import os
import secrets

# http.client 가 처음 import 될 때 ssl 이 없으면 https 를 영영 못 쓴다 — server(http.server)
# 보다 먼저 ssl 을 불러 둔다(공지 텔레그램 전달용, notice._ensure_ssl 참고).
from . import notice
notice._ensure_ssl()

from .fake_ocx import FakeOcx  # noqa: E402
from .server import make_server  # noqa: E402


def _load_config() -> None:
    """설정을 환경에 로드 — my_magic.cfg 우선, .env 폴백(하위호환). best-effort.

    .env 는 AnySign(XecureWeb)이 전자봉투로 가로채 암호 창을 띄우므로 확장자를 바꿨다
    (2026-07-15). 사이드카는 cwd(레포 루트)에서 찾는다."""
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    for name in ("my_magic.cfg", ".env"):
        if load_dotenv(name):
            return


def _build_ocx(fake: bool):
    if fake:
        return FakeOcx(
            prices={"AAPL": {"price": 158.32, "name": "Apple Inc",
                             "base_price": 157.0}},
            balances=[{"stock_code": "AAPL", "qty": 1, "avg_price": 150.0}],
        )
    # 자격증명(.env)을 환경에 로드 — 사이드카 단독 기동/서브프로세스 기동 모두 대상.
    _load_config()
    from . import hana_ocx_impl, notice, popup_guard  # 지연 import: RealOcx 는 32bit 전용
    # 긴급공지·다중접속을 텔레그램으로(설정 없거나 꺼져 있으면 로그만).
    notify = notice.notifier_from_env(os.environ)
    # CommLogin 이 '인증서 만료공지' 모달에서 멈추지 않도록 로그인 **전에** 감시 프로세스를
    # 띄운다(2026-12-07 사이드카가 listening 전에 갇힘). 스레드는 GIL 때문에 못 돈다.
    popup_guard.spawn()
    ocx = hana_ocx_impl.RealOcx(notify=notify)
    ocx.connect()
    return ocx


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="sidecar_hana")
    parser.add_argument("--fake", action="store_true",
                        help="FakeOcx(인메모리)로 기동(데모/테스트)")
    args = parser.parse_args(argv)

    # .env 로드(토큰/포트/자격증명을 읽기 전에 반영). best-effort.
    _load_config()

    token = os.environ.get("HANA_SIDECAR_TOKEN") or secrets.token_urlsafe(16)
    host = os.environ.get("HANA_SIDECAR_HOST", "127.0.0.1")
    port = int(os.environ.get("HANA_SIDECAR_PORT", "8899"))

    ocx = _build_ocx(args.fake)
    server = make_server(ocx, token, host=host, port=port)
    bound_host, bound_port = server.server_address
    print(f"[sidecar_hana] listening on http://{bound_host}:{bound_port} "
          f"(fake={args.fake})", flush=True)
    print(f"[sidecar_hana] X-Hana-Token: {token}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
