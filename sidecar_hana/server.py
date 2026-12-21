"""localhost REST 서버 (http.server 기반, 새 의존성 없음).

라우트(IPC 계약, JSON 값은 USD 소수):
  GET  /health           -> {ok: true, logged_in: bool}         (토큰 불필요)
  GET  /price?code=AAPL  -> {stock_code, price, name, base_price}
  GET  /balance          -> [{stock_code, qty, avg_price}]
  GET  /order_status?start=YYYYMMDD&end=YYYYMMDD&code=&fill_state=
                         -> [{ordr_dt, ord_no, stock_code, order_qty, filled_qty,
                              fill_price, remain_qty, status_code, status_name,
                              reject_reason}]   (fill_state: 0전체/1체결/2미체결)
  POST /order  {code, side, qty, price?, order_type} -> {ord_no, return_code, return_msg}
  POST /cancel {code, org_ord_no, qty}               -> {ord_no, return_code, return_msg}

/health 를 제외한 모든 라우트는 헤더 X-Hana-Token 을 검증하고, 불일치 시 401.
127.0.0.1 바인딩(로컬 주문 노출 방지).
"""
from __future__ import annotations

import json
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

from .ocx_port import OcxPort


def _order_payload(res: dict) -> dict:
    return {
        "ord_no": str(res.get("ord_no", "")),
        "return_code": int(res.get("return_code", 0)),
        "return_msg": str(res.get("return_msg", "")),
    }


def _status_payload(row: dict) -> dict:
    """OTS4296Q23 1행을 IPC 계약 형태로 정규화(값은 USD 소수)."""
    return {
        "ordr_dt": str(row.get("ordr_dt", "")),
        "ord_no": str(row.get("ord_no", "")),
        "stock_code": str(row.get("stock_code", "")),
        "order_qty": int(row.get("order_qty", 0) or 0),
        "filled_qty": int(row.get("filled_qty", 0) or 0),
        "fill_price": float(row.get("fill_price", 0.0) or 0.0),
        "remain_qty": int(row.get("remain_qty", 0) or 0),
        "status_code": str(row.get("status_code", "")),
        "status_name": str(row.get("status_name", "")),
        "reject_reason": str(row.get("reject_reason", "")),
    }


class _Handler(BaseHTTPRequestHandler):
    server_version = "HanaSidecar/0.1"
    # HTTP/1.0: 연결당 1요청 후 종료(keep-alive 없음). 단일 스레드 서버가
    # 유휴 keep-alive 연결에 묶여 다음 연결을 못 받는 데드락을 피한다
    # (RealOcx 는 thread-affinity 로 단일 스레드 필수 → make_server 주석 참조).
    protocol_version = "HTTP/1.0"

    # 액세스 로그 억제(테스트 잡음 방지)
    def log_message(self, *args) -> None:  # noqa: D401
        pass

    @property
    def _ocx(self) -> OcxPort:
        return self.server.ocx  # type: ignore[attr-defined]

    @property
    def _token(self) -> str:
        return self.server.token  # type: ignore[attr-defined]

    def _send(self, status: int, payload) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        # 데이터 라우트가 실제로 200을 돌려준 시각 = 사이드카 '데이터 생존' 신호.
        # OCX 반행(half-hang) 시 get_price/get_balance 가 예외/무응답이라 여기 도달 못 함
        # → last_data_ok 정지 → /health 의 data_idle 이 증가해 외부 워치독이 감지한다.
        # /health 자체는 OCX 상태와 무관하게 항상 200이므로 제외(오탐 방지).
        if status == 200 and urlparse(self.path).path != "/health":
            self.server.last_data_ok = time.monotonic()  # type: ignore[attr-defined]

    def _authed(self) -> bool:
        ok = self.headers.get("X-Hana-Token") == self._token
        if ok:
            # 앱(인증 요청=시세 폴링 등)의 마지막 접촉 시각 기록 → /health 의 생존신호.
            self.server.last_client = time.monotonic()  # type: ignore[attr-defined]
        return ok

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", 0) or 0)
        raw = self.rfile.read(length) if length > 0 else b""
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def do_GET(self) -> None:
        self._guarded(self._route_get)

    def do_POST(self) -> None:
        self._guarded(self._route_post)

    def _guarded(self, route) -> None:
        """라우트 실행을 감싸 OCX 예외를 502 로 변환한다. 예외가 핸들러까지 전파되면
        socketserver 가 연결을 끊어 앱엔 'Server disconnected', 콘솔엔 트레이스백이
        쏟아진다(2026-07-15 AMD 순간 빈응답). 502 로 돌려 앱이 다음 틱에 재시도하게 한다.
        502 는 성공이 아니므로 last_data_ok 미갱신 → 반행 감지(data_idle)는 그대로 유지."""
        try:
            route()
        except Exception as e:
            self._ocx_error(e)

    def _ocx_error(self, exc: Exception) -> None:
        import sys
        msg = f"{type(exc).__name__}: {exc}"
        try:
            print(f"[sidecar_hana] OCX 오류 → 502: {msg[:300]}", file=sys.stderr, flush=True)
        except Exception:
            pass
        try:
            self._send(502, {"error": "ocx_error", "detail": msg[:500]})
        except Exception:
            pass   # 이미 응답 일부가 나갔거나 연결이 끊긴 경우

    # --- GET ---------------------------------------------------------
    def _route_get(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/health":
            now = time.monotonic()
            last = getattr(self.server, "last_client", None)
            idle = None if last is None else round(now - last, 1)
            last_ok = getattr(self.server, "last_data_ok", None)
            data_idle = None if last_ok is None else round(now - last_ok, 1)
            self._send(200, {
                "ok": True,
                "logged_in": bool(getattr(self._ocx, "logged_in", False)),
                "client_idle": idle,  # 앱 마지막 폴링(인증 요청) 후 경과초(None=아직 없음)
                "data_idle": data_idle,  # 데이터 라우트 마지막 성공(200) 후 경과초 — 반행 감지용
                # data_idle 이 None(한 번도 성공 없음)이면 워치독이 영원히 '정상'으로 본다
                # — 2026-09-07 실측 사각지대. uptime 을 줘야 "기동 후 이만큼 지나도록
                # 한 번도 데이터가 없다"를 판정할 수 있다.
                "uptime": round(now - getattr(self.server, "started_at", now), 1),
            })
            return

        if not self._authed():
            self._send(401, {"error": "unauthorized"})
            return

        if path == "/price":
            qs = parse_qs(parsed.query)
            code = (qs.get("code") or [""])[0]
            data = self._ocx.get_price(code)
            self._send(200, {
                "stock_code": code,
                "price": data.get("price"),
                "name": data.get("name", ""),
                "base_price": data.get("base_price"),
            })
            return

        if path == "/balance":
            rows = self._ocx.get_balance()
            self._send(200, [
                {"stock_code": r["stock_code"], "qty": r["qty"],
                 "avg_price": r["avg_price"]}
                for r in rows
            ])
            return

        if path == "/account":
            self._send(200, self._ocx.get_account())
            return

        if path == "/order_status":
            qs = parse_qs(parsed.query)
            start = (qs.get("start") or [""])[0]
            end = (qs.get("end") or [""])[0]
            if not start or not end:
                self._send(400, {"error": "start and end required (YYYYMMDD)"})
                return
            code = (qs.get("code") or [""])[0]
            fill_state = (qs.get("fill_state") or [""])[0]
            rows = self._ocx.get_order_status(
                start_date=start, end_date=end,
                code=code or None, fill_state=fill_state or "0")
            self._send(200, [_status_payload(r) for r in rows])
            return

        self._send(404, {"error": "not found"})

    # --- POST --------------------------------------------------------
    def _route_post(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if not self._authed():
            # 바디를 소비해 커넥션 keep-alive 정합 유지
            self._read_json()
            self._send(401, {"error": "unauthorized"})
            return

        body = self._read_json()

        if path == "/order":
            res = self._ocx.place_order(
                body.get("code"),
                body.get("side"),
                int(body.get("qty", 0) or 0),
                body.get("price"),
                body.get("order_type"),
            )
            self._send(200, _order_payload(res))
            return

        if path == "/cancel":
            res = self._ocx.cancel_order(
                body.get("code"),
                body.get("org_ord_no"),
                int(body.get("qty", 0) or 0),
            )
            self._send(200, _order_payload(res))
            return

        self._send(404, {"error": "not found"})


def make_server(ocx: OcxPort, token: str, host: str = "127.0.0.1",
                port: int = 0) -> HTTPServer:
    """FakeOcx/RealOcx 를 감싸는 http.server 서버 인스턴스를 만든다.

    바인딩은 생성 시점에 완료된다(port=0 이면 OS 가 포트 할당 →
    server.server_address 로 실제 포트 확인). 호출측이 serve_forever/
    shutdown 을 관리한다.

    ★ 단일 스레드(HTTPServer). RealOcx(QAxWidget/COM)는 생성 스레드(메인)에
    thread-affinity 가 있어, 요청을 워커 스레드로 처리하면(ThreadingHTTPServer)
    OCX 콜백이 메인 이벤트루프로만 배달돼 워커에서 타임아웃한다. 단일 스레드면
    핸들러가 serve_forever 와 같은 메인 스레드에서 돌아 get_price 의 processEvents
    가 콜백을 정상 펌프한다. 10초 폴링 단일 클라이언트라 동시성 불필요.
    """
    server = HTTPServer((host, port), _Handler)
    server.ocx = ocx        # type: ignore[attr-defined]
    server.token = token    # type: ignore[attr-defined]
    server.last_client = None   # type: ignore[attr-defined]  앱 마지막 폴링 시각(monotonic)
    server.last_data_ok = None  # type: ignore[attr-defined]  데이터 라우트 마지막 성공 시각(monotonic)
    server.started_at = time.monotonic()  # type: ignore[attr-defined]  uptime 기준(반행 사각지대 보완)
    return server
