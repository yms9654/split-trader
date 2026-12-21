from __future__ import annotations

import sqlite3
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS stocks (
    stock_code      TEXT PRIMARY KEY,
    max_levels      INTEGER NOT NULL,
    entry_mode      TEXT NOT NULL,
    buy_enabled     INTEGER NOT NULL,
    sell_enabled    INTEGER NOT NULL,
    buy_order_type  TEXT NOT NULL,
    sell_order_type TEXT NOT NULL,
    pb_enabled      INTEGER,
    pb_trigger_pct  REAL,
    pb_amount       INTEGER,
    pb_order_type   TEXT,
    pb_window_days  INTEGER
);

CREATE TABLE IF NOT EXISTS levels (
    stock_code    TEXT NOT NULL,
    level         INTEGER NOT NULL,
    drop_pct      REAL NOT NULL,
    profit_pct    REAL NOT NULL,
    invest_amount INTEGER NOT NULL,
    PRIMARY KEY (stock_code, level)
);

CREATE TABLE IF NOT EXISTS tranches (
    stock_code    TEXT NOT NULL,
    level         INTEGER NOT NULL,
    status        TEXT NOT NULL,
    qty           INTEGER NOT NULL,
    avg_buy_price INTEGER NOT NULL,
    buy_date      TEXT,
    buy_key       TEXT,
    PRIMARY KEY (stock_code, level)
);

CREATE TABLE IF NOT EXISTS pending_orders (
    ord_no      TEXT PRIMARY KEY,
    stock_code  TEXT NOT NULL,
    level       INTEGER NOT NULL,
    side        TEXT NOT NULL,
    qty         INTEGER NOT NULL,
    price       INTEGER NOT NULL,
    order_type  TEXT NOT NULL,
    placed_at   TEXT NOT NULL,
    -- 접수 당시 거래소 라우팅(KRX/SOR/NXT). 취소는 원주문이 얹힌 거래소로 내야 한다.
    venue       TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS realized_pnl (
    stock_code   TEXT NOT NULL,
    level        INTEGER NOT NULL,
    side         TEXT NOT NULL,
    qty          INTEGER NOT NULL,
    price        INTEGER NOT NULL,
    amount       INTEGER NOT NULL,
    profit_money INTEGER NOT NULL,
    profit_pct   REAL NOT NULL,
    traded_at    TEXT NOT NULL,
    buy_key      TEXT NOT NULL,
    PRIMARY KEY (stock_code, buy_key, level, side, traded_at)
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- 계좌 요약(예수금 등) 이력. 금액 단위는 브로커 클라이언트와 같다(국내 원, 미국 센트).
CREATE TABLE IF NOT EXISTS account_snapshots (
    taken_at   TEXT NOT NULL,
    deposit    INTEGER,
    deposit_d2 INTEGER,
    orderable  INTEGER,
    total_buy  INTEGER,
    total_eval INTEGER,
    total_pnl  INTEGER,
    pnl_pct    REAL,
    est_asset  INTEGER
);
"""


# 기존 DB 에 뒤늦게 추가된 컬럼. CREATE TABLE IF NOT EXISTS 는 이미 있는 테이블에
# 컬럼을 붙여주지 않으므로 여기서 따로 확인해 ALTER 한다. (테이블, 컬럼, 정의)
_ADDED_COLUMNS = (
    ("pending_orders", "venue", "TEXT NOT NULL DEFAULT ''"),
)


def _add_missing_columns(conn: sqlite3.Connection) -> None:
    for table, col, decl in _ADDED_COLUMNS:
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if not have:          # 테이블 자체가 없으면 _SCHEMA 가 방금 만들었어야 한다
            continue
        if col not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")


def create_schema(conn: sqlite3.Connection) -> None:
    """필요한 테이블을 생성한다(이미 있으면 무시) + 누락 컬럼을 보강한다."""
    conn.executescript(_SCHEMA)
    _add_missing_columns(conn)
    conn.commit()


def connect(path: str | Path) -> sqlite3.Connection:
    """my_magic 저장용 DB에 연결하고 스키마를 보장한다."""
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    create_schema(conn)
    return conn
