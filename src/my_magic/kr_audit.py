"""국내 장 종료 시점의 보유 및 당일 매도 구간을 분봉과 대조한다."""
import csv
import gzip
import re
import sqlite3
from collections import defaultdict
from datetime import datetime

from .marketcalendar import kr_session_hours
from .store.timeutil import to_kst


def inspect_window(bars, start, stop, target):
    # 매수·주문과 같은 분은 고가와 주문의 선후를 모른다.
    return [t for t, high in bars if start < t < stop and high >= target
            and ("0800" <= t < "0850" or "0900" <= t < "1530" or "1540" <= t < "2000")]


def _logs(root, day):
    orders, gaps = defaultdict(list), defaultdict(list)
    for path in sorted(root.glob("my_magic.log*")):
        if not re.fullmatch(r"my_magic\.log(?:\.\d+)?", path.name):
            continue
        with path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                if not line.startswith(day):
                    continue
                minute = line[11:16].replace(":", "")
                order = re.search(r"\[(\w+)\] SELL 접수.*? (\d+)차 ", line)
                gap = re.search(r"\[(\w+)\] KR_FEED gap_s=([\d.]+)", line)
                if order:
                    orders[order[1], int(order[2])].append(minute)
                if gap:
                    gaps[gap[1]].append((minute, float(gap[2])))
    return orders, gaps


def report(root, day):
    date = datetime.fromisoformat(day).date()
    prefix = date.strftime("%Y%m%d")
    opening = kr_session_hours(extended=True, on=date)[0].strftime("%H%M")
    orders, gaps = _logs(root, day)
    # 당일 청산된 차수는 원매수 키로 복원. 동일 차수 재진입은 별개로 본다.
    db = sqlite3.connect((root / "my_magic.db").as_uri() + "?mode=ro", uri=True)
    try:
        # stock_names는 별도 보조 테이블로 신규 DB에는 없을 수 있다.
        names = (dict(db.execute("SELECT stock_code, name FROM stock_names"))
                 if db.execute("SELECT 1 FROM sqlite_master WHERE name='stock_names'").fetchone()
                 else {})
        rows = db.execute("""
            WITH windows AS (
              SELECT stock_code, level, avg_buy_price, buy_date, NULL FROM tranches WHERE qty>0
              UNION ALL
              SELECT s.stock_code, s.level, b.price, b.traded_at, s.traded_at
              FROM realized_pnl s LEFT JOIN realized_pnl b
                ON b.stock_code=s.stock_code AND b.level=s.level AND b.side='BUY'
                AND b.buy_key=s.buy_key AND b.traded_at<s.traded_at
              WHERE s.side='SELL' AND substr(s.traded_at,1,10)=?
            )
            SELECT w.*, l.profit_pct, s.sell_enabled
            FROM windows w LEFT JOIN levels l USING(stock_code,level)
            LEFT JOIN stocks s USING(stock_code)
            ORDER BY w.stock_code,w.level
        """, (day,)).fetchall()
    finally:
        db.close()
    result = [f"# {day} 국내 매도 점검", "",
              "장 마감 설정 기준. 분봉 고가는 체결 가능성을 보장하지 않음. 같은 분의 선후는 제외.",
              f"매도 접수 로그 {sum(map(len, orders.values()))}건. 매도 기록 {sum(bool(r[4]) for r in rows)}건.",
              ""]
    cache = {}
    for code, level, avg, bought, sold, pct, enabled in rows:
        name = names.get(code)
        label = f"{name or code} {level}차"
        if not avg or not bought or pct is None or not enabled:
            result.append(f"- {label} 매수 기록 또는 매도 설정 확인 필요")
            continue
        if code not in cache:
            path = root / "bars_kr_min1" / f"{code}_min1.csv.gz"
            try:
                with gzip.open(path, "rt") as f:
                    cache[code] = [(r["ts"][8:12], float(r["high"])) for r in csv.DictReader(f)
                                   if r["ts"].startswith(prefix) and r["ts"][8:12] >= opening]
            except (OSError, EOFError, ValueError, KeyError):
                cache[code] = []
            if not cache[code]:
                result.append(f"- {name or code} 당일 분봉 없음 또는 읽기 실패")
            if gaps[code]:
                t, seconds = max(gaps[code], key=lambda item: item[1])
                result.append(f"- {name or code} 수신 간격 16초 이상 {len(gaps[code])}회, 최대 {seconds:g}초 ({t})")
        buy = to_kst(bought)
        start = buy.strftime("%H%M") if buy.date() == date else "0000"
        stop = to_kst(sold).strftime("%H%M") if sold else "2000"
        times = sorted(t for t in orders[code, level] if start <= t <= stop)
        target = round(avg * (1 + pct / 100))
        hits = inspect_window(cache[code], start, times[0] if times else stop, target)
        if hits:
            status = "후속 접수" if times else "접수 기록 없음"
            result.append(f"- {label} 목표 {target:,}원 도달 후보 {hits[0]}부터 {len(hits)}개 봉 ({status})")
        if times and not sold:
            result.append(f"- {label} 매도 접수 후 체결 기록 없음 ({times[0]})")
        if sold and not times:
            result.append(f"- {label} 체결만 확인됨. 접수 로그 확인 필요")
    return "\n".join(result) + "\n"
