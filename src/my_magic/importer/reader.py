"""매직스플릿 SQLite(읽기전용 복사본) → 도메인 모델 읽기."""
from __future__ import annotations

import sqlite3

from ..engine.models import Position, StockConfig, RealizedTrade
from .mapping import map_realized, map_stock_config, map_tranche


def _connect_ro(db_path: str) -> sqlite3.Connection:
    """원본을 절대 변경하지 않도록 읽기전용·immutable로 오픈."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro&immutable=1", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def read_all(
    db_path: str, *, currency: str = "USD",
) -> tuple[dict[str, StockConfig], dict[str, Position], list[RealizedTrade]]:
    """(종목코드→StockConfig, 종목코드→Position, 실현손익 목록)을 읽어 반환.

    currency: 원본 금액 해석. "USD"=센트(×100, 미국), "KRW"=원(1:1, 국내).
    """
    conn = _connect_ro(db_path)
    try:
        configs: dict[str, StockConfig] = {}
        for row in conn.execute("SELECT * FROM tb_auto_config"):
            cfg = map_stock_config(dict(row), currency=currency)
            configs[cfg.stock_code] = cfg

        positions: dict[str, Position] = {}
        for row in conn.execute("SELECT * FROM tb_trade ORDER BY tr_code, tr_num"):
            d = dict(row)
            t = map_tranche(d, currency=currency)
            code = d["tr_code"]
            positions.setdefault(code, Position(code, {})).tranches[t.level] = t

        realized = [map_realized(dict(row), currency=currency)
                    for row in conn.execute("SELECT * FROM tb_history")]

        return configs, positions, realized
    finally:
        conn.close()
