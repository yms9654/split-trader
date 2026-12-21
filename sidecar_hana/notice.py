"""하나 에이전트 공지 → 텔레그램.

에이전트는 긴급공지(151)·다중접속(150)·팝업(160)을 OnAgentEventHandler 로 보내는데,
지금까지는 콘솔 로그에만 남아 아무도 보지 못했다. 이 셋만 텔레그램으로 넘긴다.
연결 이벤트(100~108)는 로그인마다 오는 잡음이라 넘기지 않는다.

전송은 데몬 스레드에서 한다 — 콜백(이벤트 펌프) 안에서 네트워크를 기다리면
사이드카가 멈춘다. 끄려면 TELEGRAM_ALERTS=0 또는 TELEGRAM_MUTE_EVENTS 에 notice.
"""
from __future__ import annotations

import json
import os
import sys
import threading
from typing import Callable, Mapping, Optional

FORWARD_CODES = {150, 151, 160}
MUTE_KEY = "notice"


def notice_text(code: int, name: str, text: str) -> Optional[str]:
    """넘길 이벤트면 텔레그램 문구, 아니면 None."""
    if code not in FORWARD_CODES:
        return None
    body = f"\n{text}" if text else ""
    return f"📢 하나 API {name}({code}){body}"


def _post(token: str, chat: str, text: str) -> None:
    import urllib.request   # 지연 import: _ensure_ssl 뒤에 불러야 https 가 등록된다
    data = json.dumps({"chat_id": chat, "text": text}).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage", data=data,
        headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=10).read()


def _ensure_ssl() -> bool:
    """HTTPS 용 ssl 을 미리 불러 둔다. 성공하면 True.

    magic32 파이썬을 conda 활성화 없이 직접 띄우면(사이드카 방식) _ssl 이 OpenSSL DLL 을
    못 찾아 https 가 'unknown url type' 으로 실패한다(2026-12-05 실측). Library\\bin 을
    PATH 에 **잠깐만** 얹어 불러오고 되돌린다 — 계속 얹어 두면 하나 OCX 의 DLL 검색
    순서까지 바뀐다. 한 번 불러온 _ssl 은 PATH 를 되돌려도 남는다.
    """
    old = os.environ.get("PATH", "")
    os.environ["PATH"] = os.path.join(sys.prefix, "Library", "bin") + os.pathsep + old
    try:
        import ssl  # noqa: F401
        return True
    except ImportError:
        return False
    finally:
        os.environ["PATH"] = old


def notifier_from_env(env: Mapping[str, str]) -> Optional[Callable[..., None]]:
    """설정이 있으면 send(msg, wait=False) 를, 없거나 꺼져 있으면 None."""
    token = (env.get("TELEGRAM_BOT_TOKEN") or "").strip()
    chat = (env.get("TELEGRAM_CHAT_ID") or "").strip()
    if not token or not chat:
        return None
    if not _ensure_ssl():
        print("[sidecar_hana] ssl 을 불러오지 못해 공지 텔레그램 전달을 끕니다", file=sys.stderr, flush=True)
        return None
    if (env.get("TELEGRAM_ALERTS") or "1").strip().lower() in ("0", "false", "no", "off"):
        return None
    muted = {e.strip().lower() for e in (env.get("TELEGRAM_MUTE_EVENTS") or "").split(",")}
    if MUTE_KEY in muted:
        return None

    def send(msg: str, wait: bool = False) -> None:
        def run():
            try:
                _post(token, chat, msg)
            except Exception:  # noqa: BLE001 — 알림 실패가 사이드카를 해치면 안 됨
                pass
        if wait:
            run()
        else:
            threading.Thread(target=run, daemon=True).start()

    return send
