"""상태 파일(앱 → 웹) 쓰기/읽기와 시장별 현황 집계.

현재가·계좌 요약은 매매 앱 메모리에만 있으므로 앱이 주기적으로 DB 옆
`<db이름>_status.json` 에 써 둔다. 웹은 이 파일과 DB 를 **읽기 전용**으로 읽기만
한다(주문·설정 변경 경로 없음). 금액 단위는 DB 와 같다(국내 원, 미국 센트).
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path

from ..engine.models import TrancheStatus
from ..marketcalendar import report_month_window
from ..store.repository import Repository
from ..store.timeutil import to_kst

# 앱은 30초마다 쓴다. 이보다 오래 갱신이 없으면 앱이 꺼졌거나 멈춘 것으로 본다.
STALE_SEC = 120


def status_path_for(db_path: str | os.PathLike) -> Path:
    p = Path(db_path)
    return p.with_name(p.stem + "_status.json")


def write_status(path: str | os.PathLike, *, prices: dict, account: dict | None,
                 active: bool, dry_run: bool, now: datetime) -> None:
    """상태를 임시 파일에 쓴 뒤 교체한다(웹이 반쯤 쓴 파일을 읽지 않게)."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({
        "updated_at": now.isoformat(), "active": active, "dry_run": dry_run,
        "prices": prices, "account": account,
    }, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def read_status(path: str | os.PathLike) -> dict | None:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _connect_ro(db_path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _realized_since(conn, prefix: str) -> int:
    r = conn.execute("SELECT COALESCE(SUM(profit_money), 0) FROM realized_pnl "
                     "WHERE side='SELL' AND traded_at LIKE ?", (prefix + "%",)).fetchone()
    return int(r[0])


def _prev_month(month: str) -> str:
    y, m = int(month[:4]), int(month[5:7])
    return f"{y - 1:04d}-12" if m == 1 else f"{y:04d}-{m - 1:02d}"


def _month_of(market: str, iso: str) -> str:
    """KST ISO 시각이 속한 리포트 월. 미국은 1일 16:00 KST 전이면 전달 세션이다."""
    month = iso[:7]
    return _prev_month(month) if iso < report_month_window(market, month)[0] else month


def monthly_realized(conn, market: str, now: datetime, months: int = 12) -> list[dict]:
    """월별 SELL 실현손익 [{month, pnl, count}] — 오래된 달부터, 거래 없는 달은 0.

    월 경계는 월간 리포트와 같다(marketcalendar.report_month_window: 미국=세션 날짜).
    첫 매도 달부터 이번 달까지, 최근 months 개만.
    """
    first = conn.execute("SELECT MIN(traded_at) FROM realized_pnl "
                         "WHERE side='SELL'").fetchone()[0]
    if not first:
        return []
    last = _month_of(market, to_kst(now).strftime("%Y-%m-%dT%H:%M:%S"))
    span = [last]
    stop = _month_of(market, first)
    while span[0] > stop and len(span) < months:
        span.insert(0, _prev_month(span[0]))
    lo = report_month_window(market, span[0])[0]
    hi = report_month_window(market, last)[1]
    rows = conn.execute("SELECT traded_at, profit_money FROM realized_pnl "
                        "WHERE side='SELL' AND traded_at >= ? AND traded_at < ?",
                        (lo, hi)).fetchall()
    agg = {m: [0, 0] for m in span}
    for ts, pnl in rows:
        a = agg.get(_month_of(market, ts))
        if a is not None:
            a[0] += pnl
            a[1] += 1
    return [{"month": m, "pnl": int(agg[m][0]), "count": agg[m][1]} for m in span]


def _latest_snapshot(conn) -> dict | None:
    try:
        r = conn.execute("SELECT * FROM account_snapshots "
                         "ORDER BY taken_at DESC LIMIT 1").fetchone()
    except sqlite3.OperationalError:      # 스냅샷 테이블이 생기기 전 DB
        return None
    return dict(r) if r else None


def _trades(conn, code: str, limit: int = 10) -> list[dict]:
    rows = conn.execute("SELECT traded_at, level, side, qty, price, profit_money, profit_pct "
                        "FROM realized_pnl WHERE stock_code=? ORDER BY traded_at DESC LIMIT ?",
                        (code, limit)).fetchall()
    return [dict(r) for r in rows]


def _next_buy(cfg, held) -> dict | None:
    """다음 차수 매수가 — strategy._buy_decisions 와 같은 식. 보유 없음·매수 꺼짐·만차면 None."""
    if not cfg.buy_enabled or not held:
        return None
    prev = max(held, key=lambda t: t.level)
    nxt = prev.level + 1
    if nxt > cfg.max_levels or nxt not in cfg.levels:
        return None
    return {"level": nxt,
            "price": round(prev.avg_buy_price * (1 - cfg.levels[nxt].drop_pct / 100))}


def deposit_pct(account: dict | None) -> float | None:
    """예수금이 총자산에서 차지하는 비중(%). 분모는 브로커 추정자산, 없으면 예수금+평가금액."""
    a = account or {}
    dep = a.get("deposit")
    if dep is None:
        return None
    total = a.get("est_asset")
    if not total:
        ev = a.get("total_eval")
        total = dep + ev if ev is not None else None
    if not total or total <= 0:
        return None
    return dep / total * 100


def build_market(db_path, status: dict | None, *, now: datetime, label: str,
                 currency: str) -> dict:
    """한 시장(앱 하나)의 현황: 계좌 요약, 종목별 차수·손익, 실현손익, 앱 상태."""
    now = to_kst(now)
    prices = (status or {}).get("prices") or {}
    conn = _connect_ro(db_path)
    try:
        repo = Repository(conn)
        names = repo.get_stock_names()
        stocks = []
        for code in repo.load_all_stock_codes():
            cfg = repo.load_stock_config(code)
            held = [t for t in repo.load_position(code).tranches.values()
                    if t.status == TrancheStatus.HOLDING and t.qty > 0]
            qty = sum(t.qty for t in held)
            cost = sum(t.qty * t.avg_buy_price for t in held)
            price = prices.get(code)
            ev = price * qty - cost if price is not None and qty else None
            tranches = []
            for t in sorted(held, key=lambda t: t.level):
                lc = cfg.levels.get(t.level)
                tranches.append({
                    "level": t.level, "qty": t.qty, "buy_price": t.avg_buy_price,
                    "buy_date": to_kst(t.buy_date).isoformat() if t.buy_date else None,
                    # strategy._sell_decisions 와 같은 식(음수 익절률 = 청산 래더)
                    "target": round(t.avg_buy_price * (1 + lc.profit_pct / 100)) if lc else None,
                    "pnl_pct": ((price / t.avg_buy_price - 1) * 100
                                if price is not None and t.avg_buy_price else None),
                })
            stocks.append({
                "code": code, "name": names.get(code, code),
                "held": max((t.level for t in held), default=0),
                "max_levels": cfg.max_levels, "qty": qty, "cost": cost, "price": price,
                "eval_pnl": ev,
                "profit_pct": (ev / cost * 100) if ev is not None and cost else None,
                "mode": ("청산" if not cfg.buy_enabled
                         else "자동" if cfg.entry_mode.value == "AUTO" else "수동"),
                "tranches": tranches, "next_buy": _next_buy(cfg, held),
                # 차수별 설정: drop_pct=직전 차수 매수가 대비 하락폭(1차는 쓰지 않음),
                # profit_pct=그 차수 매수가 대비 익절폭(음수면 청산 래더)
                "levels": [{"level": n, "drop_pct": cfg.levels[n].drop_pct,
                            "profit_pct": cfg.levels[n].profit_pct,
                            "held": any(t.level == n for t in held)}
                           for n in sorted(cfg.levels) if n <= cfg.max_levels],
                "trades": _trades(conn, code),
            })
        realized_today = _realized_since(conn, now.strftime("%Y-%m-%d"))
        realized_month = _realized_since(conn, now.strftime("%Y-%m"))
        monthly = monthly_realized(conn, "us" if currency == "USD" else "kr", now)
        snap = _latest_snapshot(conn)
    finally:
        conn.close()

    account = (status or {}).get("account") or snap
    updated = (status or {}).get("updated_at")
    age = (now - to_kst(updated)).total_seconds() if updated else None
    priced = [s for s in stocks if s["eval_pnl"] is not None]
    return {
        "label": label, "currency": currency,
        "account": account,
        "deposit_pct": deposit_pct(account),
        "account_at": updated if (status or {}).get("account") else (snap or {}).get("taken_at"),
        "stocks": stocks,
        "eval_pnl": sum(s["eval_pnl"] for s in priced) if priced else None,
        "cost": sum(s["cost"] for s in stocks),
        "realized_today": realized_today, "realized_month": realized_month,
        "monthly": monthly,
        "app": {"running": age is not None and age <= STALE_SEC,
                "active": bool((status or {}).get("active")),
                "dry_run": bool((status or {}).get("dry_run")),
                "updated_at": updated},
    }
