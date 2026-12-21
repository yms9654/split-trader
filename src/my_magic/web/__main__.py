"""python -m my_magic.web [--port 8787] — 국내·미국 DB 를 읽는 상태 웹을 띄운다.

Quick Tunnel 로 인터넷에 공개되므로 비밀번호가 필수다(my_magic.cfg):
  STATUS_WEB_PASSWORD_HASH  my_magic.web.auth.hash_password() 결과
  STATUS_WEB_SECRET         쿠키 서명 키(바꾸면 모든 로그인이 풀린다)
설정이 없으면 띄우지 않는다. 로컬에서만 볼 땐 --no-auth.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from .auth import Auth
from .server import make_server


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--no-auth", action="store_true", help="비밀번호 없이(로컬 확인용)")
    a = ap.parse_args()
    try:
        from dotenv import load_dotenv
        load_dotenv(Path(__file__).resolve().parents[3] / "my_magic.cfg")
    except ImportError:
        pass
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "my_magic"
    logging.basicConfig(filename=base / "status_web.log", level=logging.WARNING,
                        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                        encoding="utf-8")
    auth = None
    if not a.no_auth:
        h = (os.environ.get("STATUS_WEB_PASSWORD_HASH") or "").strip()
        secret = (os.environ.get("STATUS_WEB_SECRET") or "").strip()
        if not h or len(secret) < 32:
            print("[abort] STATUS_WEB_PASSWORD_HASH / STATUS_WEB_SECRET 미설정", file=sys.stderr)
            return 1
        auth = Auth(h, secret=secret)
    markets = [("국내", str(base / "my_magic.db"), "KRW"),
               ("미국", str(base / "my_magic_hana.db"), "USD")]
    make_server(a.host, a.port, markets=markets, auth=auth).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
