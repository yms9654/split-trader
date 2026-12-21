"""상태 웹 비밀번호 로그인. Cloudflare Tunnel 로 인터넷에 공개되므로 앱이 직접 막는다.

비밀번호는 PBKDF2 해시로만 설정에 둔다(STATUS_WEB_PASSWORD_HASH). 로그인하면 HMAC 으로
서명한 만료 시각을 쿠키로 준다 — 서버에 세션 저장소가 없어 재시작해도 로그인이 유지된다.
짧은 비밀번호는 무차별 대입에 약하므로 연속 실패 시 잠근다(잠금은 전역, 맞는 비밀번호도 거절).
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time

_ITER = 200_000


def hash_password(pw: str, *, salt: str | None = None, iterations: int = _ITER) -> str:
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${dk.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        algo, it, salt, want = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        got = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), int(it)).hex()
    except (ValueError, AttributeError):
        return False
    return hmac.compare_digest(got, want)


class Auth:
    COOKIE = "mm_session"

    def __init__(self, password_hash: str, *, secret: str, session_days: int = 30,
                 max_fail: int = 5, lock_sec: int = 1800):
        self._hash = password_hash
        self._key = secret.encode()
        self.session_sec = session_days * 86400
        self.max_fail, self.lock_sec = max_fail, lock_sec
        self._fails = 0
        self._locked_until = 0.0
        self._lock = threading.Lock()

    def _sign(self, exp: str) -> str:
        return hmac.new(self._key, exp.encode(), hashlib.sha256).hexdigest()

    def issue(self, *, now: float | None = None) -> str:
        exp = str(int((now if now is not None else time.time()) + self.session_sec))
        return f"{exp}.{self._sign(exp)}"

    def valid(self, token: str | None, *, now: float | None = None) -> bool:
        if not token or "." not in token:
            return False
        exp, sig = token.split(".", 1)
        if not exp.isdigit() or not hmac.compare_digest(sig, self._sign(exp)):
            return False
        return int(exp) > (now if now is not None else time.time())

    def login(self, pw: str, *, now: float | None = None) -> str:
        """'ok' | 'bad' | 'locked'."""
        now = now if now is not None else time.time()
        with self._lock:
            if now < self._locked_until:
                return "locked"
            if verify_password(pw, self._hash):
                self._fails = 0
                return "ok"
            self._fails += 1
            if self._fails >= self.max_fail:
                self._fails = 0
                self._locked_until = now + self.lock_sec
            return "bad"
