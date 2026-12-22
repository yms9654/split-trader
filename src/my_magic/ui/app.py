"""데스크탑 앱 진입점."""
from __future__ import annotations

import functools
import logging
import os
import socket
import sys
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from zoneinfo import ZoneInfo

from ..broker.factory import build_broker
from ..config.settings import (broker_kind, load_hana_settings,
                                load_kiwoom_ocx_settings, load_settings)
from ..kr_routing import KrVenueRouter
from ..marketcalendar import (is_kr_market_open, is_kr_regular_session,
                              is_krx_market_open, is_us_market_open,
                              is_us_regular_session, us_trading_date)

# 시장 시계: 체결확인 조회일·일일한도 날짜 기준을 시장 타임존으로 고정(기기 로컬 비의존).
_ET = ZoneInfo("America/New_York")
_KST = ZoneInfo("Asia/Seoul")


def _et_now() -> datetime:
    return datetime.now(_ET)


def _kst_now() -> datetime:
    return datetime.now(_KST)
from ..store.db import connect
from ..store.repository import Repository


def display_currency_for(kind: str) -> str:
    """UI 표시 통화: 미국(하나)=USD 센트, 그 외(국내 키움 REST/OCX)=KRW 원."""
    return "USD" if kind == "hana" else "KRW"


def acquire_single_instance(kind: str, port: int | None = None):
    """같은 브로커의 중복 실행 방지용 락 소켓을 잡는다. 성공 시 소켓, 이미 실행 중이면 None.

    localhost 고정 포트를 브로커별로 점유(국내 47920 / 미국 47921). 소켓을 프로세스
    생존 동안 열어두면 종료 시 OS 가 자동 해제하므로 스테일 락 파일 문제가 없다. 국내·
    미국은 포트가 달라 동시 실행 허용, 같은 브로커의 2번째 인스턴스만 차단(중복주문 방지).
    port 로 락 포트를 덮어쓸 수 있다(테스트 격리용 — 운영 포트와 실앱 충돌 방지).
    """
    if port is None:
        port = 47921 if kind == "hana" else 47920
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):   # Windows: 하이재킹 방지(배타 점유)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        s.bind(("127.0.0.1", port))
        s.listen(1)
        return s
    except OSError:
        s.close()
        return None


def default_db_path(kind: str = "kiwoom") -> str:
    """브로커별 스토어 분리: 하나(미국)=my_magic_hana.db, 키움(국내)=my_magic.db.

    부모 폴더는 공통(로그/.env 탐색이 .parent 를 쓰므로 유지). 하나·키움이 한
    스토어를 공유하면 하나(미국) 앱이 국내 종목까지 조회/주문하려는 오작동이
    생기므로 브로커별로 파일을 나눈다. MY_MAGIC_DB 로 여전히 덮어쓸 수 있다.
    """
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "my_magic"
    base.mkdir(parents=True, exist_ok=True)
    fname = "my_magic_hana.db" if kind == "hana" else "my_magic.db"
    return str(base / fname)


def log_path_for(kind: str = "kiwoom") -> Path:
    """브로커별 로그 파일 경로: 미국(하나)=my_magic_hana.log, 국내(키움)=my_magic.log.

    두 앱이 한 파일을 공유하면 로그·알림·모니터가 어느 앱인지 오인하므로 분리한다.
    """
    fname = "my_magic_hana.log" if kind == "hana" else "my_magic.log"
    return Path(default_db_path()).parent / fname


def setup_file_logging(kind: str = "kiwoom") -> str:
    """my_magic 로그를 브로커별 파일로 기록(회전). 경로 반환."""
    path = log_path_for(kind)
    fh = RotatingFileHandler(path, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S"))
    lg = logging.getLogger("my_magic")
    lg.setLevel(logging.INFO)
    lg.addHandler(fh)
    return str(path)


def base_dir() -> Path:
    """설정(.env) 탐색 기준 폴더. exe로 패키징되면 exe 폴더, 아니면 실행 폴더."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path.cwd()


# 설정 파일명 — my_magic.cfg 우선, .env 는 폴백(하위호환).
# .env 는 AnySign(XecureWeb)이 전자봉투로 가로채 기동 시 암호 창을 띄우므로 확장자를
# 바꿨다(2026-07-15). 이름만 다를 뿐 형식은 동일(dotenv KEY=VALUE).
CONFIG_NAMES = ("my_magic.cfg", ".env")


def find_env_file() -> str:
    """설정 파일 탐색: 폴더는 (1) exe/실행 폴더 → (2) %LOCALAPPDATA%\\my_magic,
    이름은 my_magic.cfg → .env 순. (2)에 두면 exe를 공유해도 비밀키가 노출되지 않는다."""
    dirs = [base_dir(), Path(default_db_path()).parent]
    for d in dirs:
        for name in CONFIG_NAMES:
            c = d / name
            if c.exists():
                return str(c)
    return str(dirs[0] / CONFIG_NAMES[0])


def icon_path(kind: str = "kiwoom") -> Path:
    """브로커별 아이콘 경로(frozen이면 _MEIPASS/assets, 아니면 프로젝트 assets).

    국내/미국 앱이 동시에 떠 있으면 작업표시줄에서 구분돼야 한다 — 안 그러면 실계좌에서
    엉뚱한 창을 조작할 위험이 있다. exe 아이콘(spec)과 Qt 창 아이콘을 모두 갈라준다.
    번들에 없으면(구버전 exe) 공용 아이콘으로 폴백.
    """
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[3]))
    assets = root / "assets"
    name = "my_magic_us.png" if kind == "hana" else "my_magic_kr.png"
    ico = assets / name
    return ico if ico.exists() else assets / "my_magic.png"


def build_controller(*, env=None, dotenv_path=None, db_path=None):
    """broker_kind(env)에 따라 (controller, is_mock)를 구성한다(Qt 비의존).

    - 'hana': 키움 설정 없이도 뜬다. load_hana_settings로 사이드카 설정을 읽고,
      하나 브로커 팩토리를 주입하며 미국장 게이트(is_us_market_open)를 트레이더에
      물린다. 표시용 is_mock은 False.
    - 'kiwoom'(기본): 기존 동작. 키움 설정 로드, 게이트 없음(항상 열림).

    설정 누락 시 각 로더가 ValueError를 던진다(호출측이 안내 메시지 처리).
    """
    from .controller import TradingController

    if env is None and dotenv_path is None:
        dotenv_path = find_env_file()
    kind = broker_kind(env=env, dotenv_path=dotenv_path)
    if db_path is None:
        db_path = os.environ.get("MY_MAGIC_DB", default_db_path(kind))
    # 자동 시작: AUTO_START=1 이면 앱 오픈 시 Dry 해제(게이트 열린 경우)+매매 시작 자동.
    from ..config.settings import _merged_env, _truthy
    auto_start = _truthy(_merged_env(env, dotenv_path).get("AUTO_START"), default=False)
    if kind == "kiwoom_ocx":
        ks = load_kiwoom_ocx_settings(env=env, dotenv_path=dotenv_path)
        # 연장시간 매매(NXT)는 세 가지가 함께 켜져야 동작한다: 개장 판정 확장,
        # 세션별 주문 라우팅, 연장시간 시장가→지정가 전환. 하나라도 빠지면
        # "장은 열렸는데 주문은 전량 거부"가 된다 — 그래서 스위치 하나로 묶는다.
        ext = ks.extended_hours
        # 라우터는 브로커 생성 시점에 클라이언트를 받아야 NXT 목록을 조회할 수 있다.
        # 클라이언트 자신에게 venue_fn 을 물려주므로 상호참조를 늦게 묶는다.
        router_box: dict = {}

        def _venue_for(code):
            r = router_box.get("r")
            return r.venue_for(code) if r else None

        def _build():
            client, realtime = build_broker(
                "kiwoom_ocx", kiwoom_ocx_settings=ks,
                venue_fn=_venue_for if ext else None)
            if ext:
                router_box["r"] = KrVenueRouter(nxt_codes_fn=client.nxt_codes)
            return client, realtime

        controller = TradingController(
            None, db_path,
            broker_factory=_build,
            market_open_check=(lambda: is_kr_market_open(extended=True)) if ext
                              else is_krx_market_open,
            market_order_ok=is_kr_regular_session if ext else None,
            # 피드 워치독 임계(정규장 30s / 연장 120s)를 가르는 세션 판정. 안 넘기면
            # 컨트롤러가 보수적으로 정규장(30s)으로 떨어져 연장시간에 오탐이 난다.
            # ext 와 무관하게 건다 — ext 가 꺼져 있으면 게이트가 정규장뿐이라 동작이
            # 같고, 나중에 켤 때 조용히 재발하지 않는다(2026-09-22 18:47 오탐).
            regular_session_check=is_kr_regular_session,
            order_venue=_venue_for if ext else None,
            live_orders_allowed=ks.live_orders,      # 기본 잠금, KIWOOM_OCX_LIVE_ORDERS=1 로 해제
            daily_buy_cap=ks.daily_buy_cap,
            daily_loss_limit=ks.daily_loss_limit,
            commission_rate=ks.commission_rate,   # 국내 위탁수수료(편도, 기본 0.015%)
            sell_tax_rate=ks.sell_tax_rate,       # 국내 매도 거래세·농특세(기본 0.20%)
            auto_start=auto_start,
            now=_kst_now)
        return controller, False

    if kind == "hana":
        hs = load_hana_settings(env=env, dotenv_path=dotenv_path)
        # 하나(미국주식): 실계좌라 실주문은 HANA_LIVE_ORDERS=1 옵트인해야 허용(기본 잠금).
        # 일일 한도·미국장 게이트·ET 시계를 키움과 동등하게 배선.
        controller = TradingController(
            None, db_path,
            broker_factory=lambda: build_broker("hana", hana_settings=hs),
            # 주간거래(23시간) 스위치: 켜면 KST 11:00~다음 날 10:00(겨울), 휴식 1시간.
            market_open_check=(functools.partial(is_us_market_open, daytime=True)
                               if hs.daytime_trading else is_us_market_open),
            session_day=us_trading_date,              # 일일 한도 = 세션 날짜
            market_order_ok=is_us_regular_session,   # 시장가는 정규장만(연장시간 지정가)
            regular_session_check=is_us_regular_session,  # 피드 임계: 프리/애프터는 120s
            live_orders_allowed=hs.live_orders,
            daily_buy_cap=hs.daily_buy_cap,
            daily_loss_limit=hs.daily_loss_limit,
            commission_rate=hs.commission_rate,       # 미국 위탁수수료(순손익 반영, 기본 0.25%)
            sell_tax_rate=hs.sell_tax_rate,           # 미국 거래세 없음(0)
            auto_start=auto_start,
            now=_et_now)
        return controller, False

    # kiwoom (기본)
    settings = load_settings(env=env, dotenv_path=dotenv_path)
    # 실주문 게이트: 모의는 항상 허용, 실계좌는 KIWOOM_LIVE_ORDERS=1 일 때만 허용.
    live_ok = settings.is_mock or settings.live_orders
    controller = TradingController(
        settings, db_path,
        market_open_check=is_krx_market_open,   # 국내장 시간 게이트(장외 미주문)
        regular_session_check=is_kr_regular_session,  # 피드 임계(이 경로는 정규장뿐 → 동작 동일)
        live_orders_allowed=live_ok,
        daily_buy_cap=settings.daily_buy_cap,        # 일일 매수한도
        daily_loss_limit=settings.daily_loss_limit,  # 일일 손실한도→자동정지
        commission_rate=settings.commission_rate,    # 국내 위탁수수료(편도)
        sell_tax_rate=settings.sell_tax_rate,        # 국내 매도 거래세·농특세
        auto_start=auto_start,
        now=_kst_now)                                # 국내장 KST 시계
    return controller, settings.is_mock


def main(argv: list[str] | None = None) -> int:
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication, QMessageBox
    from .window import MainWindow

    app = QApplication(argv if argv is not None else sys.argv)

    dotenv_path = find_env_file()
    kind = broker_kind(dotenv_path=dotenv_path)
    ico = icon_path(kind)          # 창 아이콘도 브로커별로(국내=KR, 미국=US)
    if ico.exists():
        app.setWindowIcon(QIcon(str(ico)))

    # 브로커별 로그 파일 분리(국내/미국 앱이 한 파일 공유 → 알림·모니터 오인 방지).
    log_path = setup_file_logging(kind)
    logging.getLogger("my_magic").info("앱 시작 — 로그 파일: %s", log_path)

    # 단일 인스턴스 가드: 같은 브로커 앱이 이미 실행 중이면 중복 실행 차단(소스/exe 무관,
    # 실계좌 중복주문 방지). 락 소켓을 app 에 붙여 프로세스 생존 동안 유지(GC 방지).
    lock = acquire_single_instance(kind)
    if lock is None:
        label = "미국주식" if kind == "hana" else "국내주식"
        logging.getLogger("my_magic").warning(
            "%s 앱이 이미 실행 중 — 중복 실행 차단(단일 인스턴스)", label)
        QMessageBox.warning(None, "이미 실행 중",
                            f"{label} 앱이 이미 실행 중입니다.\n중복 실행을 막았습니다.")
        return 1
    app._instance_lock = lock  # type: ignore[attr-defined]

    # 오류 알림(텔레그램): .env 에 토큰/chat_id 있으면 WARNING+ 로그를 전달(없으면 no-op).
    from ..alerts import setup_telegram_alerts
    from ..config.settings import _merged_env
    setup_telegram_alerts(_merged_env(None, dotenv_path))
    # UI 표시 통화: 국내(키움)=원 1:1, 미국(하나)=USD 센트. 표시 포맷만 좌우.
    from ..broker.money import set_display_currency
    currency = display_currency_for(kind)
    set_display_currency(currency)
    db_path = os.environ.get("MY_MAGIC_DB", default_db_path(kind))
    try:
        controller, is_mock = build_controller(dotenv_path=dotenv_path,
                                                db_path=db_path)
    except ValueError as e:
        appdata = Path(default_db_path()).parent
        if kind == "hana":
            msg = (f"{e}\n\n'.env' 파일을 실행 파일과 같은 폴더 또는\n{appdata}\n에 "
                   f"만들고 HANA_SIDECAR_URL / HANA_SIDECAR_TOKEN\n"
                   f"(선택: HANA_POLL_INTERVAL)를 입력하세요.")
        else:
            msg = (f"{e}\n\n'.env' 파일을 실행 파일과 같은 폴더 또는\n{appdata}\n에 "
                   f"만들고 KIWOOM_APPKEY / KIWOOM_SECRETKEY / KIWOOM_IS_MOCK / "
                   f"KIWOOM_ACCOUNT\n를 입력하세요. (예시: .env.example)")
        QMessageBox.critical(None, "설정 필요", msg)
        return 1

    ui_repo = Repository(connect(db_path))   # UI 전용 읽기 연결
    window = MainWindow(ui_repo, is_mock=is_mock, controller=controller, currency=currency)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
