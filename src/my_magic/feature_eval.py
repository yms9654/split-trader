"""지표 예측력 평가 — 앞 구간 지표가 뒤 구간 성과를 맞히는지 잰다.

설계: docs/superpowers/specs/2026-09-18-feature-predictive-eval-design.md

순위상관 하나만 보면 안 된다. 표본이 550종목이면 rho=+0.121 도 유의하게 나오지만,
그 순위로 고른 상위 30종목은 뒤 구간에 한 종목도 남지 않았다(2026-08-20 실측).
그래서 잔존수와 초과수익을 함께 낸다.
"""
from __future__ import annotations

import random
import statistics
from typing import Mapping, Sequence


def _average_ranks(values: Sequence[float]) -> list[float]:
    """동점을 평균 순위로 묶는다.

    동점을 입력 순서대로 매기면 같은 자료인데도 순서만 바꾸면 상관계수가 달라진다.
    기존 `validate_ladder.spearman` 이 그렇게 동작하므로 여기서는 새로 구현한다.
    """
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        shared = (i + j) / 2 + 1          # 1부터 시작하는 평균 순위
        for m in range(i, j + 1):
            ranks[order[m]] = shared
        i = j + 1
    return ranks


def spearman(pairs: Sequence[tuple[float, float]]) -> float:
    """스피어만 순위상관. 표본이 2개 미만이거나 한쪽이 전부 동점이면 0.0 이다."""
    if len(pairs) < 2:
        return 0.0
    xs = _average_ranks([a for a, _ in pairs])
    ys = _average_ranks([b for _, b in pairs])
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    if vx <= 0 or vy <= 0:
        return 0.0                         # 순위 정보가 없으면 상관도 없다
    return cov / (vx ** 0.5 * vy ** 0.5)


def top_n_retention(feature_ranked: Sequence[str], target_ranked: Sequence[str],
                    n: int) -> int:
    """앞 구간 상위 n 종목 중 뒤 구간 상위 n 종목에 남은 개수.

    2026-08-20 실측에서 이 값이 0/30 이었다. 순위상관이 낮게나마 양수였는데도
    상위권이 통째로 바뀌었기 때문에, 상관계수와 별도로 봐야 하는 값이다.
    """
    return len(set(feature_ranked[:n]) & set(target_ranked[:n]))


def median_lift(values: Mapping[str, float], top_codes: Sequence[str]) -> float:
    """상위 종목의 중앙값에서 전체 중앙값을 뺀 값.

    순위가 맞는지가 아니라 실제로 수익에 기여하는지를 나타낸다. 값이 없는 종목은
    계산에서 빼고, 상위 목록이 비어 있으면 0.0 이다.
    """
    if not values:
        return 0.0
    picked = [values[c] for c in top_codes if c in values]
    if not picked:
        return 0.0
    return statistics.median(picked) - statistics.median(list(values.values()))


def verdict(measurements: Sequence[Mapping[str, float]], *,
            incumbent_rhos: Sequence[float], k: int,
            rho_floor: float = 0.20, lift_floor: float = 5.0,
            alpha: float = 0.05) -> dict:
    """지표 하나의 합격 여부를 판정한다 — 설계서 §4 의 P1~P4.

    **방향을 결과로 고르지 못하게 한다.** 지표마다 값이 클수록 좋은지 작을수록 좋은지
    미리 확신하기 어렵다. 그래서 양쪽 측정값을 모두 받아 두되, **세 기준일의 상관 부호가
    모두 같을 때만** 그 방향을 인정한다. 부호가 하나라도 어긋나면 P1 에서 떨어지므로,
    방향을 고르는 자유가 결과를 유리하게 만드는 데 쓰이지 못한다.

    기준일 수와 현행 지표 측정값 수가 다르면 판정하지 않는다. 한 구간이라도 측정하지
    못한 지표를 통과시키면 일관성 기준이 무너진다.
    """
    blank = {"direction": 0, "p1": False, "p2": False, "p3": False,
             "p4": False, "passed": False}
    if not measurements or len(measurements) != len(incumbent_rhos) or k < 1:
        return blank

    rhos = [float(m["rho"]) for m in measurements]
    if all(r > 0 for r in rhos):
        direction = 1
    elif all(r < 0 for r in rhos):
        direction = -1
    else:
        direction = 0

    p1 = direction != 0 and all(abs(r) >= rho_floor for r in rhos)
    key = "lift" if direction == 1 else "lift_low"
    p2 = direction != 0 and all(float(m[key]) >= lift_floor for m in measurements)
    mean_abs = sum(abs(r) for r in rhos) / len(rhos)
    incumbent = sum(abs(r) for r in incumbent_rhos) / len(incumbent_rhos)
    p3 = mean_abs > incumbent
    p4 = all(float(m["p"]) < alpha / k for m in measurements)
    return {"direction": direction, "p1": p1, "p2": p2, "p3": p3, "p4": p4,
            "passed": p1 and p2 and p3 and p4}


def permutation_p(pairs: Sequence[tuple[float, float]], *, trials: int = 200,
                  seed: int = 0) -> float:
    """지표를 무작위로 섞었을 때 관측된 상관 이상이 나오는 비율.

    부호와 무관하게 절댓값으로 비교한다. 지표에 따라 음의 상관이 유용할 수 있기
    때문이다. 시드를 고정하므로 같은 입력에서 항상 같은 값이 나온다.
    """
    if len(pairs) < 2 or trials <= 0:
        return 1.0
    observed = abs(spearman(pairs))
    xs = [a for a, _ in pairs]
    ys = [b for _, b in pairs]
    rng = random.Random(seed)
    hits = 0
    for _ in range(trials):
        shuffled = ys[:]
        rng.shuffle(shuffled)
        if abs(spearman(list(zip(xs, shuffled)))) >= observed:
            hits += 1
    return hits / trials
