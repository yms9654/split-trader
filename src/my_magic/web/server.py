"""읽기 전용 상태 웹 서버. 127.0.0.1 에만 붙고, 외부 공개는 Cloudflare Quick Tunnel 이 맡는다.

GET  /            휴대폰용 페이지(page.html) — 로그인 전엔 비밀번호 화면
GET  /api/status  시장별 현황 JSON (로그인 전엔 401)
POST /login       비밀번호 확인 → 서명 쿠키
그 외 경로·메서드는 거절한다(주문·설정 변경 경로가 없다).
"""
from __future__ import annotations

import json
import logging
import urllib.parse
from http.cookies import SimpleCookie
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ..store.timeutil import KST
from .status import build_market, read_status, status_path_for

log = logging.getLogger("my_magic.web")
_PAGE = (Path(__file__).with_name("page.html")).read_bytes()
_LOGIN = """<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>my_magic</title>
<style>body{font-family:system-ui,sans-serif;background:#111;color:#eee;display:flex;
min-height:100vh;align-items:center;justify-content:center;margin:0}
form{display:flex;flex-direction:column;gap:12px;width:220px}
input,button{font-size:20px;padding:10px;border-radius:8px;border:1px solid #444;
background:#222;color:#eee;text-align:center}.e{color:#f77;text-align:center}</style></head>
<body><form method="post" action="login"><div style="text-align:center">my_magic</div>
<input name="password" type="password" inputmode="numeric" autocomplete="current-password"
autofocus placeholder="비밀번호"><button>확인</button>{msg}</form></body></html>"""


def _login_page(msg: str = "") -> bytes:
    return _LOGIN.replace("{msg}", f'<div class="e">{msg}</div>' if msg else "").encode("utf-8")


def snapshot(markets, now: datetime | None = None) -> dict:
    now = now or datetime.now(KST)
    out = []
    for label, db_path, currency in markets:
        try:
            out.append(build_market(db_path, read_status(status_path_for(db_path)),
                                    now=now, label=label, currency=currency))
        except Exception as e:          # 한 시장이 깨져도 다른 시장은 보여 준다
            log.exception("현황 집계 실패: %s", label)
            out.append({"label": label, "currency": currency, "error": type(e).__name__})
    return {"now": now.isoformat(), "markets": out}


def make_server(host: str, port: int, *, markets, auth=None) -> ThreadingHTTPServer:
    """auth 가 None 이면 로그인 없이 연다(로컬 전용·테스트용)."""
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: bytes, ctype: str, headers=()) -> None:
            self.send_response(code)
            for k, v in headers:
                self.send_header(k, v)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _authed(self) -> bool:
            if auth is None:
                return True
            c = SimpleCookie(self.headers.get("Cookie", ""))
            m = c.get(auth.COOKIE)
            return auth.valid(m.value if m else None)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if not self._authed():
                if path == "/":
                    self._send(200, _login_page(), "text/html; charset=utf-8")
                elif path == "/api/status":
                    self._send(401, b"login required", "text/plain")
                else:
                    self._send(404, b"not found", "text/plain")
                return
            if path == "/":
                self._send(200, _PAGE, "text/html; charset=utf-8")
            elif path == "/api/status":
                body = json.dumps(snapshot(markets), ensure_ascii=False).encode("utf-8")
                self._send(200, body, "application/json; charset=utf-8")
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self):
            if auth is None or self.path.split("?", 1)[0] != "/login":
                self._send(404, b"not found", "text/plain")
                return
            n = min(int(self.headers.get("Content-Length") or 0), 4096)
            form = urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8", "replace"))
            res = auth.login((form.get("password") or [""])[0])
            html = "text/html; charset=utf-8"
            if res == "ok":
                cookie = (f"{auth.COOKIE}={auth.issue()}; Max-Age={auth.session_sec}; "
                          "Path=/; HttpOnly; Secure; SameSite=Strict")
                self._send(303, b"", "text/plain", [("Location", "./"), ("Set-Cookie", cookie)])
            elif res == "locked":
                log.warning("상태 웹 로그인 잠김 — 연속 실패")
                self._send(429, _login_page("여러 번 틀려 잠겼습니다. 30분 뒤 다시 시도하세요."), html)
            else:
                log.warning("상태 웹 로그인 실패")
                self._send(401, _login_page("비밀번호가 틀렸습니다."), html)

        def log_message(self, fmt, *args):     # 접속 로그는 남기지 않는다(stderr 소음)
            pass

    return ThreadingHTTPServer((host, port), Handler)
