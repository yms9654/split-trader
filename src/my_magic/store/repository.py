from __future__ import annotations

import json
import sqlite3
from collections import Counter
from datetime import datetime

from ..broker.models import PendingOrder
from .timeutil import to_kst_iso
from ..engine.models import (
    EntryMode, OrderType, TrancheStatus,
    LevelConfig, StockConfig, ProfitBooster, Tranche, Position, RealizedTrade,
)


class Repository:
    """my_magic SQLite 저장소. StockConfig/Position/RealizedTrade를 영속화."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.conn.row_factory = sqlite3.Row

    # --- StockConfig ---

    def save_stock_config(self, cfg: StockConfig, *, insert_only: bool = False) -> None:
        """Save stock and settings atomically, optionally rejecting duplicates."""
        pb = cfg.profit_booster
        insert = """INSERT INTO stocks (stock_code, max_levels, entry_mode, buy_enabled,
                   sell_enabled, buy_order_type, sell_order_type,
                   pb_enabled, pb_trigger_pct, pb_amount, pb_order_type, pb_window_days)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"""
        if insert_only:
            conflict = "ON CONFLICT(stock_code) DO NOTHING"
        else:
            conflict = """ON CONFLICT(stock_code) DO UPDATE SET
                   max_levels=excluded.max_levels, entry_mode=excluded.entry_mode,
                   buy_enabled=excluded.buy_enabled, sell_enabled=excluded.sell_enabled,
                   buy_order_type=excluded.buy_order_type,
                   sell_order_type=excluded.sell_order_type,
                   pb_enabled=excluded.pb_enabled, pb_trigger_pct=excluded.pb_trigger_pct,
                   pb_amount=excluded.pb_amount, pb_order_type=excluded.pb_order_type,
                   pb_window_days=excluded.pb_window_days"""
        params = (
            cfg.stock_code, cfg.max_levels, cfg.entry_mode.value,
            int(cfg.buy_enabled), int(cfg.sell_enabled),
            cfg.buy_order_type.value, cfg.sell_order_type.value,
            None if pb is None else int(pb.enabled),
            None if pb is None else pb.trigger_pct,
            None if pb is None else pb.amount,
            None if pb is None else pb.order_type.value,
            None if pb is None else pb.window_days,
        )
        with self.conn:
            result = self.conn.execute(insert + " " + conflict, params)
            if result.rowcount == 0:
                raise ValueError("이미 등록된 종목입니다.")
            if not insert_only:
                self.conn.execute("DELETE FROM levels WHERE stock_code=?", (cfg.stock_code,))
            self.conn.executemany(
                "INSERT INTO levels (stock_code, level, drop_pct, profit_pct, invest_amount) "
                "VALUES (?,?,?,?,?)",
                [(cfg.stock_code, lc.level, lc.drop_pct, lc.profit_pct, lc.invest_amount)
                 for lc in cfg.levels.values()],
            )

    def load_stock_config(self, stock_code: str) -> StockConfig:
        row = self.conn.execute(
            "SELECT * FROM stocks WHERE stock_code=?", (stock_code,)).fetchone()
        if row is None:
            raise KeyError(stock_code)
        level_rows = self.conn.execute(
            "SELECT * FROM levels WHERE stock_code=? ORDER BY level", (stock_code,)).fetchall()
        levels = {
            r["level"]: LevelConfig(r["level"], r["drop_pct"], r["profit_pct"],
                                    r["invest_amount"])
            for r in level_rows
        }
        # 전역 전략 사용 종목: 자체 차수값을 전역 차수값으로 치환(트레이더가 자동 반영).
        if self.uses_global_strategy(stock_code):
            g = self.get_global_strategy()
            if g:
                levels = {lv: LevelConfig(lv, g[lv][0], g[lv][1], g[lv][2])
                          for lv in range(1, row["max_levels"] + 1) if lv in g}
        pb = None
        if row["pb_enabled"] is not None:
            pb = ProfitBooster(bool(row["pb_enabled"]), row["pb_trigger_pct"],
                               row["pb_amount"], OrderType(row["pb_order_type"]),
                               row["pb_window_days"])
        return StockConfig(
            row["stock_code"], row["max_levels"], EntryMode(row["entry_mode"]),
            bool(row["buy_enabled"]), bool(row["sell_enabled"]),
            OrderType(row["buy_order_type"]), OrderType(row["sell_order_type"]),
            levels, profit_booster=pb,
        )

    def load_all_stock_codes(self) -> list[str]:
        return [r[0] for r in self.conn.execute(
            "SELECT stock_code FROM stocks ORDER BY stock_code")]

    # --- Position ---

    def _write_position(self, pos: Position) -> None:
        self.conn.execute("DELETE FROM tranches WHERE stock_code=?", (pos.stock_code,))
        self.conn.executemany(
            "INSERT INTO tranches (stock_code, level, status, qty, avg_buy_price, "
            "buy_date, buy_key) VALUES (?,?,?,?,?,?,?)",
            [(pos.stock_code, t.level, t.status.value, t.qty, t.avg_buy_price,
              to_kst_iso(t.buy_date), t.buy_key)
             for t in pos.tranches.values()],
        )

    def save_position(self, pos: Position) -> None:
        self._write_position(pos)
        self.conn.commit()

    def record_sell(self, pos: Position, realized: RealizedTrade) -> None:
        """실현손익 기록과 차수 상태 변경을 단일 트랜잭션으로 커밋(원자성)."""
        self._write_realized([realized])
        self._write_position(pos)
        self.conn.commit()

    def commit_buy_fill(self, pos: Position, realized: RealizedTrade,
                        ord_no: str) -> None:
        """매수 원장행(side='BUY') + 차수 상태 + 미체결행 제거를 단일 트랜잭션으로 커밋.

        체결 커밋과 pending 제거가 별개 트랜잭션이면, 그 사이 크래시/락으로
        pending 이 남아 다음 스윕/재시작에서 같은 주문이 재커밋된다. 하나의
        커밋으로 묶어 재커밋(멱등성 위반)을 원천 차단한다.

        **원장 행은 필수 인자다.** 실매매 전환(2026-07) 이후 매수를 원장에 남기지
        않아 일일 리포트가 매수만 앱 로그에서 셌고, 로그 회전으로 매수가 누락됐다
        (2026-09-29). 기본값을 두면 호출부가 빠뜨려도 조용히 통과하므로 두지 않는다.
        """
        self._write_realized([realized])
        self._write_position(pos)
        self.conn.execute("DELETE FROM pending_orders WHERE ord_no=?", (ord_no,))
        self.conn.commit()

    def commit_sell_fill(self, pos: Position, realized: RealizedTrade,
                         ord_no: str) -> None:
        """매도 실현손익+차수상태+미체결행 제거를 단일 트랜잭션으로 커밋.

        SELL 재커밋은 realized_pnl PK(traded_at 포함)가 매번 달라져 INSERT OR
        IGNORE 로도 걸러지지 않아 실현손익이 이중집계된다. 실현 기록과 pending
        제거를 원자화하여 재커밋 자체가 불가능하게 만든다(pending 이 곧 멱등성 키).
        """
        self._write_realized([realized])
        self._write_position(pos)
        self.conn.execute("DELETE FROM pending_orders WHERE ord_no=?", (ord_no,))
        self.conn.commit()

    def load_position(self, stock_code: str) -> Position:
        rows = self.conn.execute(
            "SELECT * FROM tranches WHERE stock_code=? ORDER BY level", (stock_code,)).fetchall()
        tranches = {}
        for r in rows:
            buy_date = datetime.fromisoformat(r["buy_date"]) if r["buy_date"] else None
            tranches[r["level"]] = Tranche(
                r["level"], TrancheStatus(r["status"]), r["qty"],
                r["avg_buy_price"], buy_date, r["buy_key"])
        return Position(stock_code, tranches)

    # --- RealizedTrade ---

    def _write_realized(self, trades: list[RealizedTrade]) -> None:
        self.conn.executemany(
            "INSERT OR IGNORE INTO realized_pnl (stock_code, level, side, qty, price, "
            "amount, profit_money, profit_pct, traded_at, buy_key) VALUES (?,?,?,?,?,?,?,?,?,?)",
            [(t.stock_code, t.level, t.side, t.qty, t.price, t.amount,
              t.profit_money, t.profit_pct, to_kst_iso(t.traded_at), t.buy_key)
             for t in trades],
        )

    def add_realized_trades(self, trades: list[RealizedTrade]) -> None:
        self._write_realized(trades)
        self.conn.commit()

    def realized_summary(self) -> dict[str, int]:
        return {r["stock_code"]: r["total"] for r in self.conn.execute(
            "SELECT stock_code, SUM(profit_money) AS total FROM realized_pnl "
            "GROUP BY stock_code")}

    def realized_rows(self) -> list[dict]:
        """매매내역(매도 실현) 원시행. UI 매매내역 패널용."""
        return [dict(r) for r in self.conn.execute(
            "SELECT stock_code, level, side, qty, price, amount, profit_money, "
            "profit_pct, traded_at FROM realized_pnl WHERE side='SELL'")]

    def realized_count(self) -> int:
        """매도 실현 건수. 매매내역 변경 감지용(값이 바뀔 때만 UI 재빌드)."""
        return self.conn.execute(
            "SELECT COUNT(*) FROM realized_pnl WHERE side='SELL'").fetchone()[0]

    def realized_total_on(self, day_prefix: str) -> int:
        """해당 날짜(YYYY-MM-DD)의 실현손익 합. 일일 손실한도 판정용.

        traded_at 은 ISO8601 문자열이라 날짜 접두사 LIKE 로 당일분을 집계한다.
        """
        r = self.conn.execute(
            "SELECT COALESCE(SUM(profit_money), 0) FROM realized_pnl "
            "WHERE side='SELL' AND traded_at LIKE ?", (day_prefix + "%",)).fetchone()
        return int(r[0])

    # --- PendingOrder (체결확인 폴링) ---

    def save_pending(self, p: PendingOrder) -> None:
        """미체결 주문을 upsert(ord_no PK). 재시작 복원용 영속화."""
        self.conn.execute(
            """INSERT INTO pending_orders
                   (ord_no, stock_code, level, side, qty, price, order_type,
                    placed_at, venue)
               VALUES (?,?,?,?,?,?,?,?,?)
               ON CONFLICT(ord_no) DO UPDATE SET
                   stock_code=excluded.stock_code, level=excluded.level,
                   side=excluded.side, qty=excluded.qty, price=excluded.price,
                   order_type=excluded.order_type, placed_at=excluded.placed_at,
                   venue=excluded.venue""",
            (p.ord_no, p.stock_code, p.level, p.side, p.qty, p.price,
             p.order_type, to_kst_iso(p.placed_at), p.venue or ""),
        )
        self.conn.commit()

    def load_pending(self) -> list[PendingOrder]:
        """전체 미체결 주문(재시작 시 self.pending 복원용)."""
        rows = self.conn.execute(
            "SELECT ord_no, stock_code, level, side, qty, price, order_type, "
            "placed_at, venue FROM pending_orders").fetchall()
        return [
            PendingOrder(r["ord_no"], r["stock_code"], r["level"], r["side"],
                         r["qty"], r["price"], r["order_type"], r["placed_at"],
                         r["venue"] or "")
            for r in rows
        ]

    def delete_pending(self, ord_no: str) -> None:
        """종결(체결/취소/거부) 시 미체결 주문 제거."""
        self.conn.execute("DELETE FROM pending_orders WHERE ord_no=?", (ord_no,))
        self.conn.commit()

    # --- Settings (전역 키-값) ---

    def get_setting(self, key: str) -> str | None:
        r = self.conn.execute(
            "SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return r[0] if r else None

    def set_setting(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO settings (key, value) VALUES (?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
        self.conn.commit()

    def get_buy_amount(self) -> int | None:
        """전역 다음 매수금액(원/센트). 미설정이면 None(종목별 config invest_amount 사용)."""
        v = self.get_setting("buy_amount")
        return int(v) if v not in (None, "") else None

    def set_buy_amount(self, amount: int) -> None:
        self.set_setting("buy_amount", str(int(amount)))

    # --- 계좌 요약 이력(예수금 등) ---

    _SNAPSHOT_KEYS = ("deposit", "deposit_d2", "orderable", "total_buy",
                      "total_eval", "total_pnl", "pnl_pct", "est_asset")

    def save_account_snapshot(self, snap: dict, at: datetime | None = None) -> None:
        """계좌 요약 한 건을 시각(KST)과 함께 쌓는다. 빠진 항목은 NULL."""
        self.conn.execute(
            "INSERT INTO account_snapshots (taken_at, " + ", ".join(self._SNAPSHOT_KEYS)
            + ") VALUES (?" + ",?" * len(self._SNAPSHOT_KEYS) + ")",
            (to_kst_iso(at or datetime.now()), *(snap.get(k) for k in self._SNAPSHOT_KEYS)))
        self.conn.commit()

    def latest_account_snapshot(self) -> dict | None:
        r = self.conn.execute(
            "SELECT * FROM account_snapshots ORDER BY taken_at DESC LIMIT 1").fetchone()
        return dict(r) if r else None

    def get_reentry_pullback_pct(self) -> float:
        """완전 청산 후 눌림목 재진입 임계(%). 0(기본)이면 즉시 재진입(종전 동작)."""
        v = self.get_setting("reentry_pullback_pct")
        try:
            return float(v) if v not in (None, "") else 0.0
        except ValueError:
            return 0.0

    def set_reentry_pullback_pct(self, pct: float) -> None:
        self.set_setting("reentry_pullback_pct", str(float(pct)))

    def last_sell_price(self, stock_code: str) -> int | None:
        """해당 종목의 가장 최근 매도(청산) 체결가. 없으면 None. 눌림목 재진입 기준가."""
        r = self.conn.execute(
            "SELECT price FROM realized_pnl WHERE stock_code=? AND side='SELL' "
            "ORDER BY traded_at DESC LIMIT 1", (stock_code,)).fetchone()
        return int(r[0]) if r else None

    # --- 전역 매매전략(차수별 하락%/수익%/금액) + 종목별 전역 사용 토글 ---

    def get_global_strategy(self) -> dict[int, tuple] | None:
        """전역 차수별 전략 {level: (drop_pct, profit_pct, invest_amount)}. 미설정 None."""
        v = self.get_setting("global_strategy")
        if not v:
            return None
        try:
            d = json.loads(v)
            return {int(k): (lv["drop"], lv["profit"], lv["amount"])
                    for k, lv in d.items()}
        except Exception:
            return None

    def set_global_strategy(self, levels: dict[int, tuple]) -> None:
        """levels={level:(drop_pct, profit_pct, invest_amount)} 를 JSON 으로 저장."""
        d = {str(lv): {"drop": dp, "profit": pp, "amount": am}
             for lv, (dp, pp, am) in levels.items()}
        self.set_setting("global_strategy", json.dumps(d))

    def _global_stocks(self) -> set:
        v = self.get_setting("global_strategy_stocks")
        try:
            return set(json.loads(v)) if v else set()
        except Exception:
            return set()

    def uses_global_strategy(self, stock_code: str) -> bool:
        return stock_code in self._global_stocks()

    def get_stock_names(self) -> dict:
        """종목코드→종목명(stock_names 테이블). 테이블 없거나 비면 빈 dict."""
        try:
            rows = self.conn.execute(
                "SELECT stock_code, name FROM stock_names").fetchall()
            return {r["stock_code"]: r["name"] for r in rows}
        except Exception:
            return {}

    def get_stock_levels(self, stock_code: str) -> dict[int, tuple]:
        """종목 자체 차수값 {level:(drop_pct, profit_pct, invest_amount)} (전역 해석 없이 raw)."""
        rows = self.conn.execute(
            "SELECT level, drop_pct, profit_pct, invest_amount FROM levels "
            "WHERE stock_code=? ORDER BY level", (stock_code,)).fetchall()
        return {r["level"]: (r["drop_pct"], r["profit_pct"], r["invest_amount"])
                for r in rows}

    def common_stock_levels(self) -> dict[int, tuple] | None:
        """종목들이 실제 쓰는 최빈 차수 사다리 {level:(drop,profit,amount)}. 종목 없으면 None.

        전역 전략 기본 템플릿용. 차수별로 따로 최빈값을 뽑으면 어떤 종목에도 없는
        조합이 만들어질 수 있어(예: 하락%는 A종목, 금액은 B종목) 위험하므로,
        사다리 '전체'를 한 단위로 세어 실재하는 설정만 고른다.
        """
        ladders = [lv for lv in (self.get_stock_levels(c)
                                 for c in self.load_all_stock_codes()) if lv]
        if not ladders:
            return None
        counts = Counter(tuple(sorted(lv.items())) for lv in ladders)
        return dict(counts.most_common(1)[0][0])

    def save_stock_levels(self, stock_code: str, levels: dict[int, tuple]) -> None:
        """종목 차수값을 levels 테이블에 반영(DELETE+INSERT). 다이얼로그 편집 저장용."""
        self.conn.execute("DELETE FROM levels WHERE stock_code=?", (stock_code,))
        self.conn.executemany(
            "INSERT INTO levels (stock_code, level, drop_pct, profit_pct, invest_amount) "
            "VALUES (?,?,?,?,?)",
            [(stock_code, lv, dp, pp, am)
             for lv, (dp, pp, am) in sorted(levels.items())])
        self.conn.commit()

    def set_uses_global(self, stock_code: str, use: bool) -> None:
        s = self._global_stocks()
        s.add(stock_code) if use else s.discard(stock_code)
        self.set_setting("global_strategy_stocks", json.dumps(sorted(s)))

    def set_entry_mode(self, stock_code: str, mode: str) -> None:
        """종목 매매방식(AUTO/MANUAL) 갱신(자동/수동 토글용)."""
        self.conn.execute("UPDATE stocks SET entry_mode=? WHERE stock_code=?",
                          (mode, stock_code))
        self.conn.commit()

    def pending_for(self, stock_code: str, level: int) -> PendingOrder | None:
        """(종목,차수)의 미체결 주문 조회(중복 억제용). 없으면 None."""
        r = self.conn.execute(
            "SELECT ord_no, stock_code, level, side, qty, price, order_type, "
            "placed_at, venue FROM pending_orders WHERE stock_code=? AND level=?",
            (stock_code, level)).fetchone()
        if r is None:
            return None
        return PendingOrder(r["ord_no"], r["stock_code"], r["level"], r["side"],
                            r["qty"], r["price"], r["order_type"], r["placed_at"],
                            r["venue"] or "")
