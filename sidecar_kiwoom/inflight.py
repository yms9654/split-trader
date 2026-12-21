"""처리 중인 요청을 파일에 남겨, 반행으로 죽어도 무엇을 하다 멎었는지 알게 한다.

**왜 필요한가.** 2026-09-14 15:35 사이드카가 5분간 완전 반행했는데(HTTP 무응답 →
단일스레드 서버의 accept 백로그 포화 → 연결거부) **로그를 한 줄도 남기지 않았다.**
`QEventLoop.exec_()` 대기는 전부 유계다(TR 30s / 주문접수 10s) — 거기서 걸렸다면
시간초과 예외가 502 와 함께 찍혔을 것이다. 안 찍혔다는 건 `exec_()` **바깥**의 동기
COM 호출(`CommRqData`/`SendOrder`)에서 갇혔다는 뜻이고, 그건 Qt 타이머로도 못 막는다.

그 상태에선 `/health` 조차 응답하지 못하므로 메모리에 담아둬도 꺼낼 수가 없다.
**미리 파일에 적어두는 것만이 프로세스 강제종료 뒤에도 남는다.**

**계측이 요청을 깨뜨리면 안 된다.** 파일 기록 실패(권한·디스크)는 전부 삼키고 요청은
그대로 진행한다 — 계측 때문에 실매매가 멈추는 건 본말전도다. 메모리 추적은 파일과
독립이라 파일이 실패해도 `/health` 의 `in_flight_sec` 는 계속 나온다.
"""
from __future__ import annotations

import os
import time
from datetime import datetime, timezone


_MARKER_NAME = "sidecar_kiwoom_inflight.txt"


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def default_marker_path(env=None) -> str:
    r"""마커 파일 경로. 로그와 같은 %LOCALAPPDATA%\my_magic 에 둔다.

    레포 안에 만들지 않는다 — 임시파일이 레포에 들어가면 커밋에 딸려간다(CLAUDE.md).
    `KIWOOM_OCX_INFLIGHT_PATH` 로 갈아끼울 수 있다. LOCALAPPDATA 가 없는 컨텍스트
    (일부 스케줄러·서비스)에서도 경로는 나와야 하므로 cwd 로 폴백한다.
    """
    env = os.environ if env is None else env
    override = (env.get("KIWOOM_OCX_INFLIGHT_PATH") or "").strip()
    if override:
        return override
    base = (env.get("LOCALAPPDATA") or "").strip()
    if base:
        return os.path.join(base, "my_magic", _MARKER_NAME)
    return os.path.join(os.getcwd(), _MARKER_NAME)


class InFlightTracker:
    """지금 처리 중인 요청 1건을 추적한다(단일스레드 서버라 동시에 하나뿐).

    감시 스레드가 `elapsed()`/`label()` 을 읽는다. 상태를 튜플 하나에 담아 **한 번의
    대입**으로 바꾸므로(CPython 에서 원자적) 락 없이도 찢어진 값을 보지 않는다.
    """

    def __init__(self, path: str, *, clock=time.monotonic, now_iso=_now_iso):
        self._path = path
        self._clock = clock
        self._now_iso = now_iso
        self._state: tuple[str, float, int] | None = None
        self._seq = 0

    # --- 요청 경계 ---
    def begin(self, label: str) -> None:
        # 일련번호를 함께 담는다 — 같은 경로를 연달아 부르면 (라벨, 시각)만으로는
        # 서로 다른 요청을 구분하지 못한다(시계 해상도가 거칠면 시각까지 같다).
        self._seq += 1
        self._state = (label, self._clock(), self._seq)
        try:
            # 덮어쓰기 — 초당 수 건이 쌓이면 로그파일이 된다. 마커는 항상 1줄이다.
            with open(self._path, "w", encoding="utf-8") as f:
                f.write(f"{self._now_iso()}\t{label}\n")
                f.flush()
                os.fsync(f.fileno())   # 반행 직전 기록이 캐시에만 남으면 의미가 없다
        except Exception:
            pass       # 계측 실패로 요청을 깨뜨리지 않는다

    def end(self) -> None:
        self._state = None
        try:
            os.remove(self._path)
        except Exception:
            pass       # 없거나 못 지워도 무해 — 다음 begin 이 덮어쓴다

    # --- 조회(감시 스레드·/health) ---
    def elapsed(self) -> float | None:
        """처리 중인 요청의 경과초. 유휴면 None."""
        s = self._state
        return None if s is None else self._clock() - s[1]

    def label(self) -> str | None:
        s = self._state
        return None if s is None else s[0]

    def snapshot(self) -> tuple[str, float, int] | None:
        """처리 중인 요청의 식별자. 같은 요청인지 구분하려는 쪽(감시)이 쓴다."""
        return self._state

    # --- 기동 시 사후분석 ---
    def take_leftover(self) -> str | None:
        """직전 프로세스가 남긴 마커를 읽고 지운다. 없으면 None.

        마커가 남아 있다 = 그 요청을 처리하던 중에 죽었다(정상 종료면 end 가 지운다).
        한 번 보고한 뒤 지워야 매 기동마다 같은 걸 반복 보고하지 않는다.
        """
        try:
            with open(self._path, encoding="utf-8") as f:
                body = f.read().strip()
        except Exception:
            return None
        try:
            os.remove(self._path)
        except Exception:
            pass
        return body or None


# 요청 하나가 이 시간을 넘기면 반행으로 본다(초). 유계 대기의 최댓값(TR 30s)에
# 여유를 더한 값 — 정상 경로는 1초 내, 가장 느린 연속조회 페이지도 수 초다.
DEFAULT_STALL_SEC = 45.0
_STALL_POLL_SEC = 5.0


def safe_print(msg: str) -> None:
    """진단 한 줄을 stderr 로. **인코딩 때문에 줄을 잃지 않는다.**

    스케줄러가 리다이렉트한 stdout/stderr 은 cp949 로 떨어진다
    (`start_kiwoom_sidecar.bat` 은 PYTHONIOENCODING 을 설정하지 않는다). cp949 에 없는
    글자(대표적으로 em dash `—`)가 하나 섞이면 `print` 가 UnicodeEncodeError 를 던지고,
    호출부의 방어적 except 가 그걸 삼켜 **줄 전체가 사라진다** — 반행을 알리려고 넣은
    로그가 정작 반행 때 없어지는 셈이다(2026-09-14 실측).

    글자를 하나씩 피해 다니면 다음 메시지에서 또 깨지므로 쓰는 쪽을 튼튼하게 둔다.
    """
    import sys
    try:
        print(msg, file=sys.stderr, flush=True)
        return
    except UnicodeEncodeError:
        pass
    except Exception:
        return        # 파이프 끊김 등 — 진단 때문에 죽지 않는다
    try:
        enc = getattr(sys.stderr, "encoding", None) or "utf-8"
        print(msg.encode(enc, "replace").decode(enc, "replace"),
              file=sys.stderr, flush=True)
    except Exception:
        pass


class StallWatch:
    """요청이 임계를 넘게 걸리면 한 줄 남긴다 — 반행이 진행 중일 때의 신호.

    마커 파일은 사후 증거고, 이건 실시간 신호다. 메인스레드가 COM 호출에 갇혀 있어도
    별도 스레드라 동작한다(GIL 이 풀리는 한). 안 풀리면 마커 파일이 남으니 손해는 없다.

    **자동 재기동은 넣지 않는다.** 외부 워치독이 이미 내려간 사이드카를 살리므로
    `os._exit` 를 해도 복구가 빨라지지 않는다. 반면 '느릴 뿐 살아 있는' 세션을 죽이면
    실매매가 끊긴다 — 이득 없이 위험만 는다. 그래서 기록만 한다.

    **한 요청당 한 번만** 경고한다. 같은 요청을 5초마다 외치면 콘솔이 묻혀
    '다음 요청도 멎었다'는 진짜 신호를 놓친다.
    """

    def __init__(self, tracker: InFlightTracker, *,
                 threshold_sec: float = DEFAULT_STALL_SEC, log=safe_print):
        self._tracker = tracker
        self._threshold = threshold_sec
        self._log = log
        self._warned: tuple[str, float, int] | None = None

    def check(self) -> bool:
        """한 번 점검. 이번 호출에서 경고했으면 True."""
        try:
            snap = self._tracker.snapshot()
            if snap is None or snap == self._warned:
                return False
            elapsed = self._tracker.elapsed()
            if elapsed is None or elapsed < self._threshold:
                return False
            self._warned = snap
            self._log(f"[sidecar_kiwoom] 반행 의심: 요청이 {elapsed:.0f}초째 "
                      f"끝나지 않는다 ({snap[0]})")
            return True
        except Exception:
            return False      # 계측이 서버를 죽이면 본말전도다

    def start(self, interval: float = _STALL_POLL_SEC):
        """데몬 스레드로 주기 점검을 시작한다. 스레드를 반환."""
        import threading

        def loop():
            while True:
                time.sleep(interval)
                self.check()

        t = threading.Thread(target=loop, name="stall-watch", daemon=True)
        t.start()
        return t
