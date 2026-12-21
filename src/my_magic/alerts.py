"""오류 알림 — my_magic 로그의 WARNING 이상을 텔레그램으로 전달.

설정(.env): TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID (+선택 TELEGRAM_ALERT_LEVEL,
TELEGRAM_ALERT_DEDUP_SEC). 미설정이면 비활성(no-op). 전송은 백그라운드 큐 워커가
담당하므로 로그를 emit 하는 매매 스레드를 네트워크로 막지 않는다(비차단). 전송
실패는 조용히 무시한다(알림 실패를 다시 로깅하면 알림 재귀가 생기므로).

폭주 억제(2026-07-13 장애): 사이드카가 죽으면 같은 로그 지점이 종목 수·재시작 수만큼
반복돼 트레이스백 범벅 알림이 수십 통 갔다. 그래서 (1) 같은 로그 지점은 dedup_window
안에서 1회만 보내고 억제 건수는 다음 전송에 합산 보고하며, (2) 알림 본문엔 트레이스백을
싣지 않는다(로그 파일에는 그대로 남는다).

주의(비밀): 토큰/chat_id 는 코드·깃에 절대 넣지 않는다. .env(gitignore) 또는
%LOCALAPPDATA%\\my_magic\\.env 에만 둔다.
"""
from __future__ import annotations

import copy
import logging
import queue
import threading
import time
from typing import Callable, Mapping, Optional

log = logging.getLogger("my_magic.alerts")

_API = "https://api.telegram.org"

# sender 시그니처: (token, chat_id, text) -> None. 테스트에서 주입 가능.
Sender = Callable[[str, str, str], None]


def send_message(token: str, chat_id: str, text: str, *,
                 client=None, timeout: float = 5.0) -> None:
    """텔레그램 sendMessage. client 미지정 시 httpx 사용."""
    import httpx
    c = client or httpx
    resp = c.post(f"{_API}/bot{token}/sendMessage",
                  json={"chat_id": chat_id, "text": text}, timeout=timeout)
    resp.raise_for_status()


def get_updates_chat_ids(token: str, *, client=None,
                         timeout: float = 5.0) -> list[tuple[int, str]]:
    """getUpdates 로 최근 대화의 (chat_id, 이름) 목록을 반환(chat_id 확인용).

    사용자가 봇에게 아무 메시지나 보낸 뒤 호출하면 자신의 chat_id 를 알 수 있다.
    """
    import httpx
    c = client or httpx
    resp = c.get(f"{_API}/bot{token}/getUpdates", timeout=timeout)
    resp.raise_for_status()
    out: list[tuple[int, str]] = []
    seen: set[int] = set()
    for u in resp.json().get("result", []):
        chat = ((u.get("message") or u.get("edited_message") or {}).get("chat")
                or {})
        cid = chat.get("id")
        if cid is not None and cid not in seen:
            seen.add(cid)
            out.append((cid, chat.get("username") or chat.get("title") or ""))
    return out


DEFAULT_DEDUP_SEC = 600.0       # 같은 로그 지점 반복은 이 시간(초) 안에서 1회만 전송


class TelegramAlertHandler(logging.Handler):
    """WARNING+ 로그레코드를 텔레그램으로 비차단 전송하는 로깅 핸들러.

    emit 은 포맷 후 큐에 넣기만 하고 즉시 반환한다(매매 스레드 비차단). 데몬
    워커가 큐를 비우며 전송한다. 전송 실패는 조용히 무시(재귀 방지).

    중복 억제: 같은 로그 지점(레벨·로거·메시지 템플릿)의 반복은 dedup_window 안에서
    첫 건만 보낸다. 인자만 다른 반복(종목코드별 실패 등)도 같은 지점으로 묶인다.
    억제된 건수는 창 만료 후 첫 전송에 "(같은 알림 N건 생략)" 으로 합산 보고한다.
    """

    def __init__(self, token: str, chat_id: str, *,
                 level: int = logging.WARNING, sender: Optional[Sender] = None,
                 maxsize: int = 100, dedup_window: float = DEFAULT_DEDUP_SEC,
                 clock: Callable[[], float] = time.monotonic):
        super().__init__(level)
        self._token = token
        self._chat_id = str(chat_id)
        self._sender: Sender = sender or send_message
        self._q: "queue.Queue[str]" = queue.Queue(maxsize=maxsize)
        self._stop = object()   # 종료 센티널
        self._dedup_window = dedup_window
        self._clock = clock
        self._last_sent: dict[tuple, float] = {}    # 로그 지점 -> 마지막 전송 시각
        self._suppressed: dict[tuple, int] = {}     # 로그 지점 -> 억제된 건수
        self._worker = threading.Thread(target=self._run, daemon=True,
                                        name="telegram-alerts")
        self._worker.start()

    def _text(self, record: logging.LogRecord) -> str:
        """알림 본문 — 트레이스백 제외. 원본 레코드는 훼손하지 않는다.

        레코드를 복사해 exc_info 를 지운 뒤 포맷한다(원본을 건드리면 파일 핸들러가
        트레이스백을 잃는다). 알림은 한 줄 요약이면 충분하고, 전체 트레이스백은
        로그 파일에서 본다."""
        r = copy.copy(record)
        r.exc_info = None
        r.exc_text = None
        r.stack_info = None
        return self.format(r)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            key = (record.levelno, record.name, record.msg)   # 로그 '지점'(인자 제외)
            now = self._clock()
            last = self._last_sent.get(key)
            if last is not None and now - last < self._dedup_window:
                self._suppressed[key] = self._suppressed.get(key, 0) + 1
                return                       # 창 안 중복 → 억제(건수만 적립)

            text = self._text(record)
            skipped = self._suppressed.pop(key, 0)
            if skipped:
                text += f"\n(같은 알림 {skipped}건 생략)"
            self._last_sent[key] = now
            self._q.put_nowait(text)
        except queue.Full:
            pass        # 폭주 시 조용히 드롭(매매 방해 금지)
        except Exception:
            pass

    def _run(self) -> None:
        while True:
            item = self._q.get()
            try:
                if item is self._stop:
                    return
                self._sender(self._token, self._chat_id, item)
            except Exception:
                pass        # 전송 실패는 조용히(로깅하면 알림 재귀)
            finally:
                self._q.task_done()

    def flush(self) -> None:
        """큐가 빌 때까지 대기(테스트/종료용)."""
        self._q.join()

    def close(self) -> None:
        try:
            self._q.put_nowait(self._stop)
        except Exception:
            pass
        super().close()


def setup_telegram_alerts(env: Mapping[str, str], *,
                          logger_name: str = "my_magic",
                          sender: Optional[Sender] = None
                          ) -> Optional[TelegramAlertHandler]:
    """env 에 TELEGRAM_BOT_TOKEN/CHAT_ID 가 있으면 알림 핸들러를 로거에 붙인다.

    미설정이면 None 반환(비활성). 반환된 핸들러는 종료 시 close 가능.

    토글: TELEGRAM_ALERTS 가 off/0/false/no 면 토큰·chat_id 가 있어도 비활성
    (테스트 기동 시 실폰 알림 방지). 미설정/on 은 기존대로 활성.
    """
    toggle = (env.get("TELEGRAM_ALERTS") or "").strip().lower()
    if toggle in {"off", "0", "false", "no", "n"}:
        log.info("텔레그램 알림 비활성 — TELEGRAM_ALERTS=%s", toggle)
        return None

    token = (env.get("TELEGRAM_BOT_TOKEN") or "").strip()
    chat_id = (env.get("TELEGRAM_CHAT_ID") or "").strip()
    if not token or not chat_id:
        log.info("텔레그램 알림 비활성 — TELEGRAM_BOT_TOKEN/CHAT_ID 미설정")
        return None

    level_name = (env.get("TELEGRAM_ALERT_LEVEL") or "WARNING").strip().upper()
    level = logging.getLevelName(level_name)
    if not isinstance(level, int):
        level = logging.WARNING

    try:
        dedup = float(env.get("TELEGRAM_ALERT_DEDUP_SEC") or DEFAULT_DEDUP_SEC)
    except ValueError:
        dedup = DEFAULT_DEDUP_SEC

    handler = TelegramAlertHandler(token, chat_id, level=level, sender=sender,
                                   dedup_window=dedup)
    handler.setFormatter(logging.Formatter(
        "[my_magic] %(levelname)s %(name)s: %(message)s"))
    # 알림 자신의 로그는 전달하지 않는다(전송 실패 로깅 시 재귀 방지).
    handler.addFilter(lambda r: not r.name.startswith("my_magic.alerts"))
    logging.getLogger(logger_name).addHandler(handler)
    log.info("텔레그램 알림 활성 — %s 이상 전달", logging.getLevelName(level))
    return handler
