"""키움 REST 응답 모델.

Quote/Holding/OrderResult 는 공용 broker.models 로 승격됨 → 여기서 재수출한다.
(기존 `from my_magic.kiwoom.models import Quote ...` import 경로 보존)
Token/KiwoomError 는 키움 고유 심볼이라 이 모듈에 유지한다.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..broker.models import Holding, OrderResult, Quote  # re-export (호환)

__all__ = ["Token", "Quote", "Holding", "OrderResult", "KiwoomError"]


@dataclass(frozen=True)
class Token:
    value: str
    token_type: str
    expires_dt: str   # YYYYMMDDhhmmss


class KiwoomError(RuntimeError):
    """키움 API가 return_code != 0 을 반환했을 때."""
