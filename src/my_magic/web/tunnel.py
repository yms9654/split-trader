"""Cloudflare Quick Tunnel 로 상태 웹을 공개하고 주소를 텔레그램으로 보낸다.

Quick Tunnel 은 계정 없이 무료지만 cloudflared 를 띄울 때마다 주소가 바뀐다 — 그래서
새 주소가 나오면 알린다. 끊기면 30초 뒤 다시 띄운다(새 주소 → 다시 알림).

    python -m my_magic.web.tunnel [--port 8787] [--exe cloudflared.exe]
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path

_URL = re.compile(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com")


def parse_url(line: str) -> str | None:
    m = _URL.search(line)
    return m.group(0) if m else None


def message(url: str) -> str:
    return f"📱 상태 웹 새 주소\n{url}"


def notify_chats(env) -> list[str]:
    """주소 수신 채팅: 본인 + TELEGRAM_REPORT_EXTRA_CHAT_IDS(국내 리포트 추가 수신자, 아내)."""
    raw = [env.get("TELEGRAM_CHAT_ID") or ""] + (env.get("TELEGRAM_REPORT_EXTRA_CHAT_IDS") or "").split(",")
    out: list[str] = []
    for c in (x.strip() for x in raw):
        if c and c not in out:
            out.append(c)
    return out


def _notify(text: str) -> None:
    from .. import alerts
    token = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if not token:
        return
    for chat in notify_chats(os.environ):
        try:
            alerts.send_message(token, chat, text)
        except Exception as e:          # noqa: BLE001 — 한 명 실패로 나머지·터널을 멈추지 않는다
            print(f"[tunnel] 텔레그램 실패: {type(e).__name__}", flush=True)


def run_once(exe: str, port: int) -> int:
    p = subprocess.Popen([exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, encoding="utf-8", errors="replace")
    sent = False
    for line in p.stdout:
        url = None if sent else parse_url(line)
        if url:
            print(f"[tunnel] {url}", flush=True)
            _notify(message(url))
            sent = True
    return p.wait()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8787)
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "my_magic"
    ap.add_argument("--exe", default=str(base / "bin" / "cloudflared.exe"))
    a = ap.parse_args(argv)
    root = Path(__file__).resolve().parents[3]
    try:
        from dotenv import load_dotenv
        load_dotenv(root / "my_magic.cfg")
    except ImportError:
        pass
    while True:
        rc = run_once(a.exe, a.port)
        print(f"[tunnel] cloudflared 종료(rc={rc}) — 30초 뒤 재시작", flush=True)
        time.sleep(30)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
