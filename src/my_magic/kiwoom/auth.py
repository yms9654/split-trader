"""키움 OAuth2 토큰 발급/관리."""
from __future__ import annotations

from datetime import datetime
from typing import Callable

import httpx

from ..config.settings import Settings
from .models import KiwoomError, Token


def issue_token(settings: Settings, *, client: httpx.Client | None = None) -> Token:
    """접근 토큰을 발급한다 (POST /oauth2/token)."""
    owns_client = client is None
    client = client or httpx.Client(timeout=10.0)
    try:
        resp = client.post(
            f"{settings.rest_base_url}/oauth2/token",
            json={
                "grant_type": "client_credentials",
                "appkey": settings.appkey,
                "secretkey": settings.secretkey,
            },
            headers={"Content-Type": "application/json;charset=UTF-8"},
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("return_code", 0) != 0:
            raise KiwoomError(
                f"토큰발급 실패 (return_code={data.get('return_code')}): "
                f"{data.get('return_msg', '')}"
            )
        return Token(
            value=data["token"],
            token_type=data.get("token_type", "bearer"),
            expires_dt=data.get("expires_dt", ""),
        )
    finally:
        if owns_client:
            client.close()


def _now() -> datetime:
    return datetime.now()


class TokenManager:
    """토큰을 캐시하고 만료 임박 시 재발급한다."""

    def __init__(self, issuer: Callable[[], Token], *,
                 now: Callable[[], datetime] = _now, buffer_seconds: int = 60):
        self._issuer = issuer
        self._now = now
        self._buffer = buffer_seconds
        self._token: Token | None = None

    def _expired(self, token: Token) -> bool:
        if not token.expires_dt:
            return False
        try:
            exp = datetime.strptime(token.expires_dt, "%Y%m%d%H%M%S")
        except ValueError:
            return False
        return (exp - self._now()).total_seconds() <= self._buffer

    def get(self) -> Token:
        if self._token is None or self._expired(self._token):
            self._token = self._issuer()
        return self._token
