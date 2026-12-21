"""매직스플릿 import CLI (dry-run / commit)."""
from __future__ import annotations

import argparse

from .engine.models import StockConfig, Position, RealizedTrade
from .importer.reader import read_all
from .importer.validate import monotonic_sell_target_warnings
from .store.db import connect
from .store.repository import Repository


def _won(n: int) -> str:
    return f"{n:,}"


def build_report(
    configs: dict[str, StockConfig],
    positions: dict[str, Position],
    realized: list[RealizedTrade],
) -> str:
    lines: list[str] = []
    lines.append(f"=== 종목 {len(configs)}개 ===")
    realized_by_code: dict[str, int] = {}
    for r in realized:
        realized_by_code[r.stock_code] = realized_by_code.get(r.stock_code, 0) + r.profit_money

    for code in sorted(configs):
        cfg = configs[code]
        lines.append(
            f"\n[{code}] 최대 {cfg.max_levels}차 · {cfg.entry_mode.value} · "
            f"매수 {cfg.buy_order_type.value}/매도 {cfg.sell_order_type.value} · "
            f"매수 {'ON' if cfg.buy_enabled else 'OFF'}/매도 {'ON' if cfg.sell_enabled else 'OFF'}"
        )
        for lvl in sorted(cfg.levels):
            lc = cfg.levels[lvl]
            lines.append(
                f"  {lvl}차: -{lc.drop_pct:g}% 매수 / +{lc.profit_pct:g}% 매도 / "
                f"{_won(lc.invest_amount)}원"
            )
        pos = positions.get(code)
        if pos and pos.tranches:
            lines.append("  보유:")
            for lvl in sorted(pos.tranches):
                t = pos.tranches[lvl]
                lines.append(
                    f"    {lvl}차 {t.status.value} {t.qty}주 @ {_won(t.avg_buy_price)}"
                )
        else:
            lines.append("  보유: 없음")
        for w in monotonic_sell_target_warnings(cfg):
            lines.append(f"  ⚠ 경고: {w}")

    lines.append("\n=== 실현손익(누적) ===")
    total = 0
    for code in sorted(realized_by_code):
        amt = realized_by_code[code]
        total += amt
        lines.append(f"  {code}: {_won(amt)}원")
    lines.append(f"  합계: {_won(total)}원")
    return "\n".join(lines)


_MARKET_CURRENCY = {"domestic": "KRW", "overseas": "USD"}


def run_import(db_path: str, *, commit: bool = False, store_path: str | None = None,
               currency: str = "USD") -> str:
    """매직스플릿 DB를 읽어 리포트 문자열을 만들고, commit이면 store에 저장.

    currency: "KRW"(국내, 원 1:1) 또는 "USD"(미국, 센트 ×100).
    """
    configs, positions, realized = read_all(db_path, currency=currency)
    report = build_report(configs, positions, realized)
    if commit:
        if not store_path:
            raise ValueError("--commit 시 store_path가 필요합니다")
        repo = Repository(connect(store_path))
        for cfg in configs.values():
            repo.save_stock_config(cfg)
        for pos in positions.values():
            repo.save_position(pos)
        repo.add_realized_trades(realized)
        report += f"\n\n저장 완료 → {store_path}"
    else:
        report += "\n\n(dry-run: 저장하지 않음. --commit으로 저장)"
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="my_magic", description="매직스플릿 import")
    sub = parser.add_subparsers(dest="cmd", required=True)
    imp = sub.add_parser("import", help="매직스플릿 DB import")
    imp.add_argument("--db", required=True, help="매직스플릿 DB(복사본) 경로")
    imp.add_argument("--market", required=True, choices=["domestic", "overseas"],
                     help="domestic=국내(원 1:1) / overseas=미국(USD 센트 ×100)")
    imp.add_argument("--commit", action="store_true", help="store에 저장(기본은 dry-run)")
    imp.add_argument("--store", help="my_magic 저장 DB 경로(commit 시 필요)")
    sub.add_parser("gui", help="데스크탑 앱 실행")
    sub.add_parser("simulate", help="가격 시나리오 시뮬레이션 실행(리포트 출력)")
    sub.add_parser("telegram-test", help="텔레그램 알림 테스트 메시지 전송")
    sub.add_parser("telegram-chatid", help="봇에게 보낸 대화의 chat_id 조회")
    args = parser.parse_args(argv)
    if args.cmd == "import":
        print(run_import(args.db, commit=args.commit, store_path=args.store,
                         currency=_MARKET_CURRENCY[args.market]))
    elif args.cmd == "gui":
        from .ui.app import main as gui_main
        return gui_main([])
    elif args.cmd == "simulate":
        from .sim.report import run_all
        print(run_all())
    elif args.cmd == "telegram-test":
        return _telegram_test()
    elif args.cmd == "telegram-chatid":
        return _telegram_chatid()
    return 0


def _load_telegram_env() -> dict:
    """.env(실행폴더 또는 %LOCALAPPDATA%\\my_magic) + 환경변수 병합."""
    from .config.settings import _merged_env
    from .ui.app import find_env_file
    return dict(_merged_env(None, find_env_file()))


def _telegram_test() -> int:
    from .alerts import send_message
    env = _load_telegram_env()
    token = (env.get("TELEGRAM_BOT_TOKEN") or "").strip()
    chat = (env.get("TELEGRAM_CHAT_ID") or "").strip()
    if not token or not chat:
        print("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID 가 .env 에 설정되어 있지 않습니다.")
        return 1
    try:
        send_message(token, chat, "my_magic 텔레그램 알림 테스트 — 정상 수신되면 설정 완료")
    except Exception as e:  # noqa: BLE001 - CLI 사용자에게 원인 표시
        print(f"전송 실패: {e}")
        return 1
    print("전송 완료 — 텔레그램을 확인하세요.")
    return 0


def _telegram_chatid() -> int:
    from .alerts import get_updates_chat_ids
    env = _load_telegram_env()
    token = (env.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if not token:
        print("TELEGRAM_BOT_TOKEN 이 .env 에 설정되어 있지 않습니다.")
        return 1
    try:
        ids = get_updates_chat_ids(token)
    except Exception as e:  # noqa: BLE001
        print(f"조회 실패: {e}")
        return 1
    if not ids:
        print("최근 대화가 없습니다. 텔레그램에서 봇에게 아무 메시지나 보낸 뒤 다시 실행하세요.")
        return 1
    print("chat_id\t이름")
    for cid, name in ids:
        print(f"{cid}\t{name}")
    print("\n위 chat_id 를 .env 의 TELEGRAM_CHAT_ID 에 설정하세요.")
    return 0
