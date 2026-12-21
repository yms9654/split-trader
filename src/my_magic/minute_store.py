"""국내 1분봉 적립 저장소 — 백테스트용. 종목별 gzip CSV 에 새 봉만 이어 붙인다.

일봉 시뮬레이션은 하루 안의 가격 순서를 몰라 수익률을 크게 부풀린다(2026-11-08 대조:
같은 1년·같은 12종목에서 일봉 +32.5% vs 1분봉 +19.1%). 키움 분봉은 과거 깊이가 짧아서
(opt10080 은 요청당 900봉, 종목당 수만 봉이 한계) 매일 쌓아야 길어진다.

gzip 은 멤버를 이어 붙여도 하나의 스트림으로 읽힌다 — 매일 파일 전체를 다시 쓰지 않는다.
마지막으로 받은 봉 시각은 상태 파일(json)에 둔다.
"""
from __future__ import annotations

import gzip
import json
import os
from datetime import date, datetime
from pathlib import Path

# opt10080 연속조회 실측 한계(5분봉 기준 35751봉, 2026-08-20). 1분봉도 같은 한계로 가정한다.
MAX_BARS = 35751
# 연장세션 08:00~20:00 ≈ 720분. 휴식 구간이 있어 실제보다 조금 크게 잡는 편이 안전하다.
BARS_PER_DAY = 720
HEADER = ("ts", "open", "low", "high", "close", "volume")


def new_rows(rows: list[dict], last_ts: str | None) -> list[dict]:
    """last_ts 이후 봉만, 시각순·중복 없이."""
    seen: dict[str, dict] = {}
    for r in rows:
        ts = str(r["ts"])
        if last_ts is None or ts > last_ts:
            seen[ts] = r
    return [seen[t] for t in sorted(seen)]


def append(path, rows: list[dict]) -> None:
    if not rows:
        return
    path = Path(path)
    fresh = not path.exists()
    with gzip.open(path, "at", encoding="utf-8", newline="") as f:
        if fresh:
            f.write(",".join(HEADER) + "\n")
        for r in rows:
            f.write(",".join(str(r[k]) for k in HEADER) + "\n")


def request_count(last_ts: str | None, today: date) -> int:
    """요청할 봉 수. 처음이면 키움이 주는 만큼 깊게, 아니면 빈 날짜만큼(+당일)."""
    if not last_ts:
        return MAX_BARS
    last = datetime.strptime(last_ts[:8], "%Y%m%d").date()
    days = (today - last).days + 1
    return min(MAX_BARS, max(1, days) * BARS_PER_DAY)


def load_state(path) -> dict[str, str]:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def save_state(path, state: dict[str, str]) -> None:
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def codes_to_collect(members: list[str], *, live: list[str], state: dict) -> list[str]:
    """지수 구성 + 운용 종목 + 예전에 받던 종목(지수에서 빠져도 계속 — 생존 편향 방지)."""
    out: list[str] = []
    for c in [*members, *live, *sorted(state)]:
        if c not in out:
            out.append(c)
    return out
