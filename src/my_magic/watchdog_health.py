"""사이드카 /health 판독 — 반행(half-hang) 감지.

**왜 필요한가**: 하나 사이드카는 주기적으로 502-반행을 낸다. `logged_in: true` 로
정상 응답하면서 **데이터 경로만 죽는다.** health 응답 여부만 보는 워치독은 그걸
"정상"으로 보고했고, 실제로는 몇 시간씩 시세가 없었다(2026-07-10 6시간 정지).

`data_idle` 은 사이드카가 마지막으로 데이터 라우트에 성공한 뒤 경과초다. 이 값이
계속 늘어나면 반행이다 — health 만으로는 절대 알 수 없는 신호다.

**오탐을 만들지 않는 것이 이 모듈의 절반이다.** 잘못된 재기동은 실매매를 끊는다:
  * `data_idle` 이 None/없음 → 기동 직후이거나 구 사이드카. **반행 아님.**
  * 휴장일·장외 → 시세가 원래 없다. 호출자가 is_open 게이트로 먼저 거른다.
  * 연장시간 → 거래가 뜸해 idle 이 길어진다. 임계를 늘린다.
"""
from __future__ import annotations

from dataclasses import dataclass

# 정규장: 5분간 데이터가 없으면 반행으로 본다. 정상 장중엔 초 단위로 갱신되므로
# 5분은 충분히 보수적이다(오탐보다 미탐이 낫다는 뜻이 아니라, 이 정도면 확실하다).
REGULAR_THRESHOLD = 300.0
# 연장시간(프리·애프터)은 거래가 뜸해 수 분 공백이 정상이다 → 3배.
EXTENDED_MULTIPLIER = 3.0


@dataclass(frozen=True)
class Verdict:
    wedged: bool
    reason: str


def data_idle_threshold(is_regular: bool, base: float = REGULAR_THRESHOLD) -> float:
    return base if is_regular else base * EXTENDED_MULTIPLIER


def data_idle_verdict(health: dict, *, threshold: float = REGULAR_THRESHOLD) -> Verdict:
    """/health 응답 → 반행 여부.

    호출 전에 **장이 열려 있는지 먼저 확인할 것.** 휴장일·장외엔 데이터가 없는 게
    정상이라 여기서 판정하면 무의미한 재기동을 반복한다.
    """
    if not health.get("logged_in"):
        return Verdict(True, "로그인 풀림(logged_in=false)")

    raw = health.get("data_idle")
    if raw is None:
        # **여기가 사각지대였다.** data_idle 이 None 이면 워치독이 영원히 '정상'으로 봤다
        # (2026-09-07 노동절: 사이드카가 한 번도 시세를 못 줘 계속 None → 감지 불가).
        # uptime 을 주면 "기동 후 이만큼 지나도록 한 번도 성공이 없다"를 판정할 수 있다.
        up = health.get("uptime")
        try:
            up = float(up) if up is not None else None
        except (TypeError, ValueError):
            up = None
        if up is not None and up > threshold:
            return Verdict(True, f"기동 후 {up:.0f}초 동안 데이터 성공이 **한 번도** 없음")
        # 기동 직후이거나 uptime 미지원(구 사이드카). 둘 다 반행으로 몰지 않는다.
        return Verdict(False, "data_idle 미지원/미측정 — 판정 보류")
    try:
        idle = float(raw)
    except (TypeError, ValueError):
        return Verdict(False, f"data_idle 값 이상({raw!r}) — 판정 보류")

    if idle > threshold:
        return Verdict(True, f"데이터 정지 의심: {idle:.0f}초 무갱신(임계 {threshold:.0f}초)")
    return Verdict(False, f"data_idle {idle:.0f}초")
