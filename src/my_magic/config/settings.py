"""키움 API 설정 로딩 (.env / 환경변수)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from dotenv import dotenv_values

_MOCK_REST = "https://mockapi.kiwoom.com"
_REAL_REST = "https://api.kiwoom.com"
_MOCK_WS = "wss://mockapi.kiwoom.com:10000/api/dostk/websocket"
_REAL_WS = "wss://api.kiwoom.com:10000/api/dostk/websocket"

# 국내(키움) 순손익 반영 기본 수수료 요율(실제 정산 기준):
#   위탁수수료 0.015%(편도, 매수·매도 공통) + 매도 거래세·농특세 0.20%(매도분만).
_KR_COMMISSION_RATE = 0.00015
_KR_SELL_TAX_RATE = 0.0020


@dataclass(frozen=True)
class Settings:
    appkey: str
    secretkey: str
    is_mock: bool
    account: str
    # 실계좌 실주문 게이트. 실계좌(is_mock=False)에서 실주문을 내려면 명시적으로
    # KIWOOM_LIVE_ORDERS=1 이어야 한다(기본 False → 실계좌라도 Dry-run 강제).
    live_orders: bool = False
    # 일일 매수 한도(원). 하루 누적 매수 접수금액이 넘으면 추가 매수 거부. None=무제한.
    daily_buy_cap: int | None = None
    # 일일 손실 한도(원, 양수). 당일 실현손익이 -이 값 이하로 내려가면 자동 정지(kill).
    daily_loss_limit: int | None = None
    # 순손익 반영 수수료 요율: 위탁수수료(편도) + 매도 거래세(매도분만). 기본=국내 실제요율.
    commission_rate: float = _KR_COMMISSION_RATE
    sell_tax_rate: float = _KR_SELL_TAX_RATE

    @property
    def rest_base_url(self) -> str:
        return _MOCK_REST if self.is_mock else _REAL_REST

    @property
    def ws_url(self) -> str:
        return _MOCK_WS if self.is_mock else _REAL_WS


def _truthy(value: str | None, default: bool = True) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


def _opt_int(value: str | None) -> int | None:
    """선택적 정수(콤마 허용). 빈 값/파싱 실패는 None(=무제한)."""
    if value is None or str(value).strip() == "":
        return None
    try:
        return int(str(value).strip().replace(",", ""))
    except ValueError:
        return None


def _opt_float(value: str | None, default: float) -> float:
    """선택적 실수. 빈 값/파싱 실패는 default. '0.25%' 같은 퍼센트 표기도 허용."""
    if value is None or str(value).strip() == "":
        return default
    s = str(value).strip()
    try:
        if s.endswith("%"):
            return float(s[:-1]) / 100.0
        return float(s)
    except ValueError:
        return default


def load_settings(*, env: Mapping[str, str] | None = None,
                  dotenv_path: str | Path | None = None) -> Settings:
    """설정을 로드한다.

    env 가 주어지면 그 매핑을 사용(테스트용). 아니면 .env 파일 + os.environ을
    병합(os.environ 우선)해서 사용한다.
    """
    if env is None:
        merged = dict(dotenv_values(dotenv_path) if dotenv_path else dotenv_values())
        merged.update(os.environ)  # 실제 환경변수가 .env를 덮어씀
        env = merged

    appkey = (env.get("KIWOOM_APPKEY") or "").strip()
    secretkey = (env.get("KIWOOM_SECRETKEY") or "").strip()
    if not appkey:
        raise ValueError("KIWOOM_APPKEY 가 설정되지 않았습니다 (.env 확인)")
    if not secretkey:
        raise ValueError("KIWOOM_SECRETKEY 가 설정되지 않았습니다 (.env 확인)")

    return Settings(
        appkey=appkey,
        secretkey=secretkey,
        is_mock=_truthy(env.get("KIWOOM_IS_MOCK"), default=True),
        account=(env.get("KIWOOM_ACCOUNT") or "").strip(),
        live_orders=_truthy(env.get("KIWOOM_LIVE_ORDERS"), default=False),
        daily_buy_cap=_opt_int(env.get("KIWOOM_DAILY_BUY_CAP")),
        daily_loss_limit=_opt_int(env.get("KIWOOM_DAILY_LOSS_LIMIT")),
        commission_rate=_opt_float(env.get("KIWOOM_COMMISSION_RATE"), _KR_COMMISSION_RATE),
        sell_tax_rate=_opt_float(env.get("KIWOOM_SELL_TAX_RATE"), _KR_SELL_TAX_RATE),
    )


# 사이드카 기본 포트와 **반드시 같아야 한다** — `sidecar_hana/__main__.py` 의
# `HANA_SIDECAR_PORT` 기본값(8899). 어긋나면 `HANA_SIDECAR_URL` 을 설정하지 않고
# 둘을 띄웠을 때 앱은 이쪽을 두드리는데 사이드카는 저쪽에서 들어 서로 못 만난다.
# 2026-09-19 까지 앱 8760 / 사이드카 8899 로 어긋나 있었다(운용 `my_magic.cfg` 가
# 8899 를 명시해 가려져 있었을 뿐). 8899 가 정본이다 — README·OPERATIONS·
# watchdog.py·aftermarket_test.py·start_us_trading.bat·stop_us.bat 이 전부 8899.
# 이 짝은 `test_hana_settings.test_default_url_port_matches_sidecar_default_port`
# 가 고정한다. 바꿀 일이 생기면 두 곳을 같이 바꿀 것.
_HANA_DEFAULT_URL = "http://127.0.0.1:8899"
_HANA_DEFAULT_POLL = 10.0


@dataclass(frozen=True)
class HanaSettings:
    """하나 32bit 사이드카 접속 설정 (localhost REST + 공유토큰)."""

    sidecar_url: str
    token: str
    poll_interval: float = _HANA_DEFAULT_POLL
    # 실주문 게이트. 하나는 실계좌(OCX)라 '모의' 개념이 없으므로, 실주문을 내려면
    # 명시적으로 HANA_LIVE_ORDERS=1 이어야 한다(기본 False → Dry-run 강제).
    live_orders: bool = False
    # 일일 매수/손실 한도(USD 센트 — 엔진 금액 표현과 동일 단위). None=무제한.
    daily_buy_cap: int | None = None
    daily_loss_limit: int | None = None
    # 순손익 반영 수수료 요율: 위탁수수료(편도, 매수·매도 공통) + 매도 거래세(매도분만).
    # 미국주식은 위탁 0.25%, 거래세 없음(SEC 수수료 미미). 매수·매도 각각 0.25% 부과.
    commission_rate: float = 0.0025
    sell_tax_rate: float = 0.0
    # 미국 23시간 거래(2026-12-07~): 주간거래(KST 11:00~18:00 겨울) 포함 매매.
    # 기본 꺼짐 → 기존 04:00~20:00 ET + 08:30~17:00 KST 차단 그대로.
    daytime_trading: bool = False


def _merged_env(env: Mapping[str, str] | None,
                dotenv_path: str | Path | None = None) -> Mapping[str, str]:
    if env is not None:
        return env
    merged = dict(dotenv_values(dotenv_path) if dotenv_path else dotenv_values())
    merged.update(os.environ)  # 실제 환경변수가 .env를 덮어씀
    return merged


def load_hana_settings(*, env: Mapping[str, str] | None = None,
                       dotenv_path: str | Path | None = None) -> HanaSettings:
    """하나 사이드카 설정을 로드한다.

    env 가 주어지면 그 매핑을 사용(테스트용). 아니면 .env + os.environ 병합.
    HANA_SIDECAR_URL / HANA_SIDECAR_TOKEN / HANA_POLL_INTERVAL 를 읽는다.
    token 이 없으면 ValueError.
    """
    env = _merged_env(env, dotenv_path)

    token = (env.get("HANA_SIDECAR_TOKEN") or "").strip()
    if not token:
        raise ValueError("HANA_SIDECAR_TOKEN 이 설정되지 않았습니다 (.env 확인)")

    sidecar_url = (env.get("HANA_SIDECAR_URL") or "").strip() or _HANA_DEFAULT_URL

    raw_poll = (env.get("HANA_POLL_INTERVAL") or "").strip()
    poll_interval = float(raw_poll) if raw_poll else _HANA_DEFAULT_POLL

    return HanaSettings(
        sidecar_url=sidecar_url,
        token=token,
        poll_interval=poll_interval,
        live_orders=_truthy(env.get("HANA_LIVE_ORDERS"), default=False),
        daily_buy_cap=_opt_int(env.get("HANA_DAILY_BUY_CAP")),
        daily_loss_limit=_opt_int(env.get("HANA_DAILY_LOSS_LIMIT")),
        commission_rate=_opt_float(env.get("HANA_COMMISSION_RATE"), 0.0025),
        sell_tax_rate=_opt_float(env.get("HANA_SELL_TAX_RATE"), 0.0),
        daytime_trading=_truthy(env.get("US_DAYTIME_TRADING"), default=False),
    )


_KIWOOM_OCX_DEFAULT_URL = "http://127.0.0.1:8770"
_KIWOOM_OCX_DEFAULT_POLL = 10.0


@dataclass(frozen=True)
class KiwoomOcxSettings:
    """키움 32bit OCX 사이드카 접속 설정 (localhost REST + 공유토큰). 금액 KRW."""

    sidecar_url: str
    token: str
    account: str          # 10자리 계좌번호(요청마다 지정)
    poll_interval: float = _KIWOOM_OCX_DEFAULT_POLL
    live_orders: bool = False
    daily_buy_cap: int | None = None
    daily_loss_limit: int | None = None
    # 순손익 반영 수수료 요율: 위탁수수료(편도) + 매도 거래세(매도분만). 기본=국내 실제요율.
    commission_rate: float = _KR_COMMISSION_RATE
    sell_tax_rate: float = _KR_SELL_TAX_RATE
    # 넥스트레이드(NXT) 연장시간 매매(08:00~20:00). 기본 잠금.
    # 켜면 세션별 라우팅(프리·애프터=NXT, 정규장=SOR)과 연장시간 지정가 전환이
    # 함께 활성화된다. 셋이 한 묶음이라 스위치 하나로 묶어 둔다.
    extended_hours: bool = False


def load_kiwoom_ocx_settings(*, env=None, dotenv_path=None) -> KiwoomOcxSettings:
    env = _merged_env(env, dotenv_path)
    token = (env.get("KIWOOM_OCX_SIDECAR_TOKEN") or "").strip()
    if not token:
        raise ValueError("KIWOOM_OCX_SIDECAR_TOKEN 이 설정되지 않았습니다 (.env 확인)")
    account = (env.get("KIWOOM_OCX_ACCOUNT") or "").strip()
    if not account:
        raise ValueError("KIWOOM_OCX_ACCOUNT(10자리)가 설정되지 않았습니다 (.env 확인)")
    url = (env.get("KIWOOM_OCX_SIDECAR_URL") or "").strip() or _KIWOOM_OCX_DEFAULT_URL
    raw_poll = (env.get("KIWOOM_OCX_POLL_INTERVAL") or "").strip()
    return KiwoomOcxSettings(
        sidecar_url=url, token=token, account=account,
        poll_interval=float(raw_poll) if raw_poll else _KIWOOM_OCX_DEFAULT_POLL,
        live_orders=_truthy(env.get("KIWOOM_OCX_LIVE_ORDERS"), default=False),
        daily_buy_cap=_opt_int(env.get("KIWOOM_OCX_DAILY_BUY_CAP")),
        daily_loss_limit=_opt_int(env.get("KIWOOM_OCX_DAILY_LOSS_LIMIT")),
        commission_rate=_opt_float(env.get("KIWOOM_OCX_COMMISSION_RATE"), _KR_COMMISSION_RATE),
        sell_tax_rate=_opt_float(env.get("KIWOOM_OCX_SELL_TAX_RATE"), _KR_SELL_TAX_RATE),
        extended_hours=_truthy(env.get("KIWOOM_OCX_EXTENDED_HOURS"), default=False),
    )


def broker_kind(*, env: Mapping[str, str] | None = None,
                dotenv_path: str | Path | None = None) -> str:
    """사용할 브로커 종류를 반환한다('kiwoom' | 'hana', 기본 'kiwoom')."""
    env = _merged_env(env, dotenv_path)
    return ((env.get("BROKER") or "kiwoom").strip() or "kiwoom").lower()
