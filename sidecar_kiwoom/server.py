"""키움 OCX 사이드카 localhost REST 서버.

  GET /health          -> {ok:true, logged_in:bool}   (토큰 불필요)
  GET /price?code=005930 -> {stock_code, price, name, base_price}  (원)
  GET /prices?codes=005930,000100 -> {quotes: [{stock_code, price, name, base_price}, ...]}
  GET /balance         -> [{stock_code, qty, avg_price}]           (원)
  GET /deposit         -> {deposit:int}   예수금(주문가능 현금, 원)
  GET /flows?code=034020&kind=investor|short|credit|foreign|program[&start=&end=&unit=qty|amount]
                       -> {code, kind, count, rows:[{date, ...}]}  수급 일별(과거→현재)
  GET /account         -> {deposit,deposit_d2,orderable,total_buy,total_eval,
                           total_pnl,pnl_pct,est_asset}  계좌 요약(원)

/health 외 모든 라우트는 헤더 X-Kiwoom-Token 을 검증하고 불일치 시 401.
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

from .inflight import safe_print
from .ocx_port import OcxPort


class _Handler(BaseHTTPRequestHandler):
    # HTTP/1.0: 연결당 1요청 후 종료(keep-alive 없음). 단일스레드 서버가 긴 OCX
    # 호출로 블록돼도 커넥션 누수/오사용이 없게 한다(클라이언트도 keep-alive 끔).
    protocol_version = "HTTP/1.0"

    def log_message(self, *args) -> None:
        pass

    @property
    def _ocx(self) -> OcxPort:
        return self.server.ocx  # type: ignore[attr-defined]

    def _send(self, status: int, payload) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json;charset=utf-8")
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
        ok = self.headers.get("X-Kiwoom-Token") == self.server.token  # type: ignore[attr-defined]
        if ok:
            # 앱(인증 요청=시세 폴링 등)의 마지막 접촉 시각 기록 → /health 의 생존신호.
            self.server.last_client = time.monotonic()  # type: ignore[attr-defined]
        return ok

    def do_GET(self) -> None:
        self._guarded(self._route_get)

    def do_POST(self) -> None:
        self._guarded(self._route_post)

    def _guarded(self, route) -> None:
        """라우트 실행을 감싸 OCX 예외를 502 로 변환한다. 예외가 핸들러까지 전파되면
        socketserver 가 연결을 끊어 앱엔 'Server disconnected', 콘솔엔 트레이스백이 쏟아진다.
        502 로 돌려 앱이 다음 틱에 재시도하게 한다. 502 는 성공이 아니므로 last_data_ok
        미갱신 → 반행 감지(data_idle)는 그대로 유지.

        **모든 요청의 단일 관문이라 여기서 '처리 중' 마커를 든다.** 반행으로 프로세스가
        강제종료돼도 마커 파일이 남아 무슨 호출에서 멎었는지 알 수 있다(2026-09-14
        15:35 반행은 로그가 한 줄도 없어 원인을 못 밝혔다 → sidecar_kiwoom/inflight.py).
        예외로 끝나도 반드시 내려놓는다 — 안 그러면 영구 '처리 중'으로 오탐이 된다."""
        tracker = getattr(self.server, "inflight", None)
        # /health 는 추적하지 않는다 — OCX 를 건드리지 않아 갇힐 일이 없고, 자기 자신을
        # '처리 중'으로 보고하면 in_flight 가 항상 "GET /health" 가 돼 쓸모가 없어진다.
        # last_data_ok 가 /health 를 제외하는 것과 같은 이유(관찰자는 관찰 대상이 아니다).
        if tracker is not None and urlparse(self.path).path == "/health":
            tracker = None
        if tracker is not None:
            tracker.begin(f"{self.command} {self.path}")
        try:
            route()
        except Exception as e:
            self._ocx_error(e)
        finally:
            if tracker is not None:
                tracker.end()

    def _ocx_error(self, exc: Exception) -> None:
        msg = f"{type(exc).__name__}: {exc}"
        # safe_print: 리다이렉트된 stderr 은 cp949 라, 예외 문구에 cp949 밖 글자가
        # 섞이면 종전 print 는 줄 전체를 잃었다(반행 원인이 여기 실리는데도).
        safe_print(f"[sidecar_kiwoom] OCX 오류 -> 502: {msg[:300]}")
        try:
            self._send(502, {"error": "ocx_error", "detail": msg[:500]})
        except Exception:
            pass   # 이미 응답 일부가 나갔거나 연결이 끊긴 경우

    def _flows(self, q: dict) -> None:
        """수급·공매도·신용·외국인 일별 행. 잘못된 kind/누락된 code 는 400 — OCX 장애(502)로
        보이면 워치독·운영자가 엉뚱한 곳을 본다. 종료일 미지정은 오늘(KST)."""
        from .flowspec import flow_tr
        code = (q.get("code", [""])[0]).strip()
        kind = (q.get("kind", ["investor"])[0]).strip().lower() or "investor"
        unit = (q.get("unit", ["qty"])[0]).strip() or "qty"
        try:
            flow_tr(kind)
        except ValueError as e:
            self._send(400, {"error": str(e)})
            return
        if not code or unit not in ("qty", "amount"):
            self._send(400, {"error": "code required, unit=qty|amount"})
            return
        end = ((q.get("end", [""])[0]).strip()
               or datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y%m%d"))
        start = (q.get("start", [""])[0]).strip()
        rows = self._ocx.get_flows(code, kind, start_date=start, end_date=end, unit=unit)
        self._send(200, {"code": code, "kind": kind, "count": len(rows), "rows": rows})

    def _route_get(self) -> None:
        u = urlparse(self.path)
        path = u.path
        if path == "/health":
            now = time.monotonic()
            tracker = getattr(self.server, "inflight", None)
            last = getattr(self.server, "last_client", None)
            idle = None if last is None else round(now - last, 1)
            last_ok = getattr(self.server, "last_data_ok", None)
            data_idle = None if last_ok is None else round(now - last_ok, 1)
            self._send(200, {"ok": True, "logged_in": bool(self._ocx.logged_in),
                             "client_idle": idle,   # 앱 마지막 폴링 후 경과초(None=아직 없음)
                             "data_idle": data_idle,  # 데이터 라우트 마지막 성공 후 경과초 — 반행 감지용
                             # 구 사이드카는 body 의 venue 를 조용히 무시하고 KRX 로 주문한다.
                             # 호출자가 SOR/NXT 지원 여부를 확인할 수 있게 능력을 노출한다.
                             # data_idle 이 None(한 번도 성공 없음)이면 워치독이 영원히
                             # '정상'으로 본다 — 2026-09-07 실측 사각지대. uptime 으로
                             # "기동 후 이만큼 지나도록 데이터가 한 번도 없다"를 잡는다.
                             "uptime": round(
                                 now - getattr(self.server, "started_at", now), 1),
                             # 지금 처리 중인 요청(없으면 None). 완전 반행이면 /health
                             # 조차 응답하지 못해 소용없지만, **느려지기만 한 부분 반행**
                             # 은 여기서 먼저 드러난다 — 워치독이 더 일찍 잡는다.
                             "in_flight": tracker.label() if tracker else None,
                             "in_flight_sec": (round(tracker.elapsed(), 1)
                                               if tracker and tracker.elapsed() is not None
                                               else None),
                             "features": ["venue", "names", "fundamentals",
                                          "transactions", "inflight", "tick_align", "multi_price",
                                          "chart_min1", "login_guard", "flows",
                                          "chart_index"]})
            return
        if not self._authed():
            self._send(401, {"error": "unauthorized"})
            return
        if path == "/price":
            code = (parse_qs(u.query).get("code", [""])[0]).strip()
            p = self._ocx.get_price(code)
            self._send(200, {"stock_code": code, "price": p["price"],
                             "name": p["name"], "base_price": p["base_price"]})
            return
        if path == "/prices":
            raw = (parse_qs(u.query).get("codes", [""])[0])
            codes = list(dict.fromkeys(c.strip() for c in raw.split(",") if c.strip()))
            self._send(200, {"quotes": self._ocx.get_prices(codes)})
            return
        if path == "/nxt_codes":
            codes = self._ocx.get_nxt_codes()
            self._send(200, {"count": len(codes), "codes": codes})
            return
        if path == "/fundamentals":
            code = (parse_qs(u.query).get("code", [""])[0]).strip()
            self._send(200, {"code": code, **self._ocx.get_fundamentals(code)})
            return
        if path == "/names":
            raw = (parse_qs(u.query).get("codes", [""])[0])
            codes = list(dict.fromkeys(c.strip() for c in raw.split(",") if c.strip()))
            self._send(200, {"names": self._ocx.get_names(codes)})
            return
        if path == "/chart":
            q = parse_qs(u.query)
            code = (q.get("code", [""])[0]).strip()
            kind = (q.get("kind", ["day"])[0]).strip() or "day"
            count = int(q.get("count", ["600"])[0] or 600)
            adjusted = (q.get("adjusted", ["1"])[0]) not in ("0", "false", "no")
            rows = self._ocx.get_chart(code, kind, count, adjusted)
            self._send(200, {"code": code, "kind": kind,
                             "count": len(rows), "rows": rows})
            return
        if path == "/flows":
            self._flows(parse_qs(u.query))
            return
        if path == "/balance":
            self._send(200, self._ocx.get_balance())
            return
        if path == "/deposit":
            self._send(200, {"deposit": int(self._ocx.get_deposit())})
            return
        if path == "/account":
            self._send(200, self._ocx.get_account())
            return
        if path == "/transactions":
            q = parse_qs(u.query)
            start = (q.get("start", [""])[0]).strip()
            end = (q.get("end", [""])[0]).strip()
            if not start or not end:
                self._send(400, {"error": "start and end required (YYYYMMDD)"})
                return
            rows = self._ocx.get_transactions(
                start, end,
                gubun=(q.get("gubun", ["1"])[0]) or "1",
                code=(q.get("code", [""])[0]),
                currency=(q.get("currency", [""])[0]),
                product=(q.get("product", ["0"])[0]) or "0")
            self._send(200, {"count": len(rows), "rows": rows})
            return
        if path == "/order_status":
            q = parse_qs(u.query)
            rows = self._ocx.get_order_status(
                start_date=(q.get("start", [""])[0]),
                end_date=(q.get("end", [""])[0]),
                code=(q.get("code", [""])[0]) or None,
                fill_state=(q.get("fill_state", ["0"])[0]),
                # %=전체/KRX/NXT/SOR. 미지정은 전체 — NXT 주문은 KRX 조회에 안 잡힌다.
                exchange=(q.get("exchange", ["%"])[0]) or "%")
            self._send(200, rows); return
        self._send(404, {"error": "not found"})

    def _read_json(self) -> dict:
        n = int(self.headers.get("Content-Length", 0) or 0)
        if not n:
            return {}
        import json as _j
        return _j.loads(self.rfile.read(n).decode("utf-8") or "{}")

    def _route_post(self) -> None:
        from urllib.parse import urlparse
        path = urlparse(self.path).path
        if not self._authed():
            self._send(401, {"error": "unauthorized"}); return
        body = self._read_json()
        if path in ("/order", "/cancel") and not self._ocx.logged_in:
            # 로그인이 반쯤 끝난 상태(사용자정보교환 실패[-99])에서 주문이 OCX 로 들어가자
            # 사이드카가 통째로 멈춰 피드까지 끊겼다(2026-11-16 10:14). OCX 에 넘기지 않는다.
            self._send(503, {"error": "not_logged_in",
                             "detail": "키움 미로그인 — 주문·취소 거절"})
            return
        if path == "/order":
            # venue 미지정 = KRX(기존 앱 호환). SOR/NXT 는 명시 전송해야 라우팅된다.
            res = self._ocx.place_order(
                str(body.get("code", "")), str(body.get("side", "")),
                int(body.get("qty", 0)), body.get("price"),
                str(body.get("order_type", "LIMIT")),
                venue=str(body.get("venue", "KRX")))
            self._send(200, res); return
        if path == "/cancel":
            # side 는 필수 — 기본값을 두면 매도 미체결을 매수취소(3)로 보내 조용히 거부된다.
            side = str(body.get("side", "")).strip().upper()
            if side not in ("BUY", "SELL"):
                self._send(400, {"error": "side_required",
                                 "detail": "side 는 BUY 또는 SELL 이어야 합니다"})
                return
            res = self._ocx.cancel_order(str(body.get("code", "")),
                                         str(body.get("org_ord_no", "")),
                                         int(body.get("qty", 0)),
                                         side=side,
                                         venue=str(body.get("venue", "KRX")))
            self._send(200, res); return
        self._send(404, {"error": "not found"})


def make_server(ocx: OcxPort, token: str, host: str = "127.0.0.1",
                port: int = 8770, inflight=None) -> HTTPServer:
    server = HTTPServer((host, port), _Handler)
    server.ocx = ocx        # type: ignore[attr-defined]
    # 처리 중 요청 추적기(InFlightTracker). None 이면 계측 없이 종전대로 동작한다.
    server.inflight = inflight  # type: ignore[attr-defined]
    server.token = token    # type: ignore[attr-defined]
    server.last_client = None   # type: ignore[attr-defined]  앱 마지막 폴링 시각(monotonic)
    server.last_data_ok = None  # type: ignore[attr-defined]  데이터 라우트 마지막 성공 시각(monotonic)
    server.started_at = time.monotonic()  # type: ignore[attr-defined]  uptime 기준(반행 사각지대 보완)
    return server
