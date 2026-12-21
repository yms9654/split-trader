"""하나 로그인 중 뜨는 모달 공지를 자동으로 닫는 감시 스레드.

2026-12-07: 법인 인증서 만료 58일 전부터 CommLogin 이 "인증서 만료공지" 창을 띄우고
버튼을 누를 때까지 돌아오지 않았다. SetOffAgentMessageBox(1) 로도 막히지 않는다.
사람이 없는 16:50 기동·워치독 재시작에서는 사이드카가 listening 전에 영영 갇힌다.

그래서 이 프로세스가 띄운 그 창을 찾아 '확인'(나중에 갱신)을 누르고, 남은 일수를
텔레그램으로 한 번 알린다. '갱신'(절차 중단)과 '더 이상 표시 안 함'은 건드리지 않는다
— 만료가 다가오는 걸 계속 알아야 한다.

**별도 프로세스로 돈다.** 처음엔 사이드카 안 데몬 스레드였는데, CommLogin(dynamicCall)이
GIL 을 쥔 채 모달에서 멈춰 스레드가 한 번도 돌지 못했다(2026-12-07 실측). 사이드카가
`spawn()` 으로 띄우면 `python -m sidecar_hana.popup_guard --parent <pid>` 가 부모가
살아 있는 동안 1초마다 확인하고, 부모가 끝나면 따라 끝난다.

창 조작은 ctypes(user32)만 쓴다(magic32 에 pywin32 가 없을 수 있다). 클릭은
PostMessage 로 보낸다 — 포그라운드 전환·마우스 이동은 잠금 화면에서 실패한다(실측).
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from typing import Callable, List, Optional, Tuple

POPUP_TITLES = ("인증서 만료공지",)
OK_TEXT = "확인"
_DAYS = re.compile(r"앞으로\s*(\d+)\s*일")
_EXPIRY = re.compile(r"만료\s*일자\s*:\s*(\d{4}-\d{2}-\d{2})")


def popup_message(title: str, texts: List[str]) -> str:
    body = " ".join(texts)
    d, e = _DAYS.search(body), _EXPIRY.search(body)
    if d:
        tail = f" (만료 {e.group(1)})" if e else ""
        return (f"🔐 하나 {title}: 인증서 만료 {d.group(1)}일 남음{tail}\n"
                "사이드카가 '확인'(나중에 갱신)을 눌러 로그인을 이어갔습니다. 인증서를 갱신해 주세요.")
    return f"🔐 하나 {title} 창을 사이드카가 '확인'으로 닫았습니다."


def dismiss_once(api, pid: int) -> List[str]:
    """이 프로세스의 대상 모달을 찾아 '확인'을 누른다. 닫은 창마다 알림 문구 하나."""
    out = []
    for hwnd, title in api.list_windows(pid):
        if title not in POPUP_TITLES:
            continue
        kids = api.children(hwnd)
        ok = [h for h, t in kids if (t or "").strip() == OK_TEXT]
        if not ok:
            continue
        api.click(ok[0])
        out.append(popup_message(title, [t for _, t in kids if t]))
    return out


def _log(s: str) -> None:
    """콘솔 로그는 cp949 리다이렉트라 이모지 print 가 예외를 낸다 — 출력 실패로 감시가
    죽으면 안 된다(2026-12-07: 첫 창을 닫은 뒤 print 예외로 알림 없이 프로세스 종료)."""
    try:
        print(s, flush=True)
    except Exception:  # noqa: BLE001
        enc = getattr(sys.stdout, "encoding", None) or "ascii"
        try:
            print(s.encode(enc, "replace").decode(enc, "replace"), flush=True)
        except Exception:  # noqa: BLE001
            pass


class Guard:
    def __init__(self, api, notify: Optional[Callable[[str], None]], pid: int):
        self.api, self.notify, self.pid = api, notify, pid
        self.dismissed = 0
        self._told = False

    def tick(self) -> None:
        try:
            msgs = dismiss_once(self.api, self.pid)
        except Exception as e:  # noqa: BLE001 — 감시 스레드는 죽지 않는다
            _log(f"[sidecar_hana] popup_guard 오류: {type(e).__name__}: {e}")
            return
        for m in msgs:
            self.dismissed += 1
            _log(f"[sidecar_hana] 모달 자동 닫기: {m.splitlines()[0]}")
            if self.notify and not self._told:
                self._told = True
                try:
                    self.notify(m)
                except Exception:  # noqa: BLE001
                    pass


class Win32Api:
    """user32 최소 래퍼(32/64bit 공용)."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self._c, self._w = ctypes, wintypes
        self.u = ctypes.WinDLL("user32", use_last_error=True)
        self._proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        self.u.SendMessageTimeoutW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
            wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
        self.u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                        wintypes.WPARAM, wintypes.LPARAM]

    def _text(self, hwnd) -> str:
        c = self._c
        buf = c.create_unicode_buffer(512)
        res = c.c_size_t()
        # WM_GETTEXT, SMTO_ABORTIFHUNG — 소유 스레드가 멈춰 있어도 0.5초 안에 돌아온다
        if not self.u.SendMessageTimeoutW(hwnd, 0x000D, 512, c.addressof(buf), 0x0002, 500,
                                          c.byref(res)):
            return ""
        return buf.value

    def _enum(self, fn, parent=None) -> list:
        found = []

        def cb(h, _):
            found.append(h)
            return True
        p = self._proc(cb)
        if parent is None:
            self.u.EnumWindows(p, 0)
        else:
            self.u.EnumChildWindows(parent, p, 0)
        return found

    def list_windows(self, pid: int) -> List[Tuple[int, str]]:
        w = self._w
        out = []
        for h in self._enum(None):
            owner = w.DWORD()
            self.u.GetWindowThreadProcessId(h, self._c.byref(owner))
            if owner.value == pid and self.u.IsWindowVisible(h):
                out.append((h, self._text(h)))
        return out

    def children(self, hwnd) -> List[Tuple[int, str]]:
        return [(h, self._text(h)) for h in self._enum(None, parent=hwnd)]

    def alive(self, pid: int) -> bool:
        k = self._c.WinDLL("kernel32", use_last_error=True)
        h = k.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = self._w.DWORD()
            return bool(k.GetExitCodeProcess(h, self._c.byref(code))) and code.value == 259
        finally:
            k.CloseHandle(h)

    def click(self, hwnd) -> None:
        lp = (5 << 16) | 5
        self.u.PostMessageW(hwnd, 0x0201, 1, lp)      # WM_LBUTTONDOWN (MK_LBUTTON)
        time.sleep(0.05)
        self.u.PostMessageW(hwnd, 0x0202, 0, lp)      # WM_LBUTTONUP


def run(api, notify, parent: int, interval: float = 1.0) -> Guard:
    """부모(사이드카)가 살아 있는 동안 감시."""
    g = Guard(api, notify, parent)
    while api.alive(parent):
        g.tick()
        time.sleep(interval)
    return g


def spawn(parent: Optional[int] = None):
    """감시 프로세스를 띄운다. 실패해도 로그인은 계속한다(None)."""
    parent = os.getpid() if parent is None else parent
    try:
        # 출력은 부모의 콘솔 로그로 — 넘기지 않으면 자식 출력이 사라진다(실측).
        out = {}
        for name in ("stdout", "stderr"):
            f = getattr(sys, name, None)
            try:
                f.fileno()
                out[name] = f
            except Exception:  # noqa: BLE001 — 파일이 아닌 stdout(테스트 등)이면 물려주지 않는다
                pass
        return subprocess.Popen(
            [sys.executable, "-u", "-m", "sidecar_hana.popup_guard", "--parent", str(parent)],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **out)
    except Exception as e:  # noqa: BLE001
        print(f"[sidecar_hana] popup_guard 기동 실패: {type(e).__name__}: {e}", flush=True)
        return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="sidecar_hana.popup_guard")
    ap.add_argument("--parent", type=int, required=True)
    a = ap.parse_args(argv)
    from . import notice
    notice._ensure_ssl()
    # 환경(텔레그램 설정)은 부모가 my_magic.cfg 를 읽어 둔 것을 물려받는다.
    notify = notice.notifier_from_env(os.environ)
    run(Win32Api(), notify, a.parent)
    time.sleep(3)                       # 마지막 알림 전송 스레드가 끝날 여유
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
