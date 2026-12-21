"""계좌 지분(좌수) 원장 — 한 계좌를 여러 사람이 나눠 가질 때 각자의 몫을 센다.

펀드와 같은 방식이다. 입출금이 생기면 **그 직전 계좌 총자산 ÷ 전체 좌수** 로 1좌 가격을
정하고, 입금액만큼 좌수를 사거나(입금) 판다(출금, 음수 금액). 입금은 1좌 가격을 바꾸지
않으므로 다른 사람의 지분율은 줄어도 몫의 금액은 그대로다. 이후 손익만 1좌 가격을 움직인다.

원금 비율(넣은 돈 ÷ 전체 원금)로 나누면 언제 넣었는지가 무시돼, 많이 오른 뒤 넣은 돈이
처음부터 있던 돈과 같은 수익을 받는다 — 그래서 좌수를 쓴다.

원장은 추가만 한다(fund_ledger). 누가 넣은 돈인지는 키움 조회로 알 수 없으므로
기록은 사람이 `scripts/fund.py` 로 남긴다.
"""
from __future__ import annotations

import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS fund_ledger (
    at TEXT NOT NULL,
    investor TEXT NOT NULL,
    amount INTEGER NOT NULL,
    nav REAL NOT NULL,
    units REAL NOT NULL,
    note TEXT
)
"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(SCHEMA)
    conn.commit()


def units_by_investor(conn: sqlite3.Connection) -> dict[str, float]:
    """투자자별 보유 좌수. 원장이 없으면 빈 dict."""
    try:
        rows = conn.execute(
            "SELECT investor, SUM(units) FROM fund_ledger GROUP BY investor").fetchall()
    except sqlite3.OperationalError:
        return {}
    return {name: u for name, u in rows if u}


def shares(conn: sqlite3.Connection) -> dict[str, float]:
    """투자자별 지분율(합 1.0). 원장이 없으면 빈 dict."""
    u = units_by_investor(conn)
    total = sum(u.values())
    return {k: v / total for k, v in u.items()} if total > 0 else {}


def init(conn: sqlite3.Connection, *, total_asset: int, others: dict[str, int],
         owner: str, nav: float, at: str) -> None:
    """현재 총자산으로 원장을 연다. others 는 소유자 외 투자자의 현재 몫(원),
    나머지는 owner 몫이다. 이미 열려 있으면 거부한다(두 번 열면 좌수가 겹친다)."""
    ensure_schema(conn)
    if units_by_investor(conn):
        raise ValueError("fund_ledger 가 이미 열려 있다")
    rest = total_asset - sum(others.values())
    if rest < 0:
        raise ValueError("다른 투자자 몫이 총자산보다 크다")
    rows = [(at, name, amt, nav, amt / nav, "init") for name, amt in others.items()]
    rows.append((at, owner, rest, nav, rest / nav, "init"))
    conn.executemany("INSERT INTO fund_ledger VALUES (?,?,?,?,?,?)", rows)
    conn.commit()


def record_flow(conn: sqlite3.Connection, investor: str, amount: int, *,
                total_asset: int, at: str, note: str = "") -> float:
    """입금(+)·출금(−) 1건을 기록하고 적용한 1좌 가격을 돌려준다.

    total_asset 은 **입출금 직전** 계좌 총자산이다(입금 전날 마감 기준). 입금 후 값을
    넣으면 입금액이 1좌 가격에 섞여 들어가 모두의 몫이 부풀려진다.
    """
    u = units_by_investor(conn)
    total = sum(u.values())
    if total <= 0:
        raise ValueError("fund_ledger 가 열려 있지 않다 — 먼저 init")
    nav = total_asset / total
    conn.execute("INSERT INTO fund_ledger VALUES (?,?,?,?,?,?)",
                 (at, investor, amount, nav, amount / nav, note))
    conn.commit()
    return nav


def asset_before(conn: sqlite3.Connection, at: str) -> int | None:
    """at 이전 마지막 계좌 기록(account_snapshots)의 추정자산. 없으면 None.

    입금 다음 날 아침 기록에는 입금액이 이미 들어 있으므로, 입출금 시각 **이전** 기록을
    1좌 가격의 기준으로 쓴다.
    """
    row = conn.execute(
        "SELECT est_asset FROM account_snapshots WHERE taken_at < ? AND est_asset > 0 "
        "ORDER BY taken_at DESC LIMIT 1", (at,)).fetchone()
    return row[0] if row else None


def latest_asset(conn: sqlite3.Connection) -> int | None:
    row = conn.execute(
        "SELECT est_asset FROM account_snapshots WHERE est_asset > 0 "
        "ORDER BY taken_at DESC LIMIT 1").fetchone()
    return row[0] if row else None


def share_lines(share: dict[str, float], *, owner: str, day_pnl: int, month_pnl: int,
                month: str, fmt, total_asset: int | None = None) -> list[str]:
    """리포트에 붙일 '소유자 외 투자자' 몫 줄. 원장이 없으면 빈 목록.

    total_asset(계좌 추정자산)을 주면 몫의 현재 금액도 붙인다. 금액은 부호 없이 쓴다.
    """
    out: list[str] = []
    for name, s in share.items():
        if name == owner:
            continue
        out.append(f"👩 {name} 지분 {s * 100:.2f}%")
        if total_asset:
            out.append(f"   현재 평가액 {round(total_asset * s):,}원")
        out += [
            f"   오늘 실현손익 몫 {fmt(round(day_pnl * s))}",
            f"   {month} 누적 몫 {fmt(round(month_pnl * s))}",
        ]
    return out
