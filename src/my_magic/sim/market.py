"""SimMarket — 시장 상태 + 오더북 + 체결 규칙 (스펙 §4.1).

증권사(브로커)를 가짜로 갈아끼운 시뮬레이션의 핵심. 시나리오 가격열과
미체결 주문(오더북)을 소유하고, tick이 진행될 때 현실적 체결을 판정한다.

이 모듈은 engine 모델에만 의존하며 kiwoom/hana 어댑터를 import 하지 않는다(단방향).
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..broker.models import Holding, OrderStatus
from ..engine.models import Action, OrderType


@dataclass
class Order:
    ord_no: str
    code: str
    action: Action        # BUY / SELL
    qty: int
    price: int            # 지정가. 시장가는 접수 시점 현재가로 채워짐.
    order_type: OrderType


@dataclass
class Fill:
    ord_no: str
    code: str
    action: Action
    qty: int
    price: int            # 실제 체결가


@dataclass
class SimMarket:
    """가격열 + 오더북 + 체결기.

    체결 규칙:
    - 지정가 매수: tick가격 <= 주문가 → 체결
    - 지정가 매도: tick가격 >= 주문가 → 체결
    - 시장가: 접수(submit) 시점의 현재가로 즉시 체결
    잔고(balance)는 '실제 체결분'만 반영한다.
    """

    ticks: list[int]
    code: str
    current_price: int = 0
    book: list[Order] = field(default_factory=list)   # 미체결 잔류 주문
    fills: list[Fill] = field(default_factory=list)    # 체결 이력
    _hold: dict[str, list[int]] = field(default_factory=dict)  # code -> [qty, avg]
    _seq: int = 0
    _orders: dict[str, Order] = field(default_factory=dict)  # ord_no -> 접수원본(전부)

    # --- 시드(시작 보유) ---

    def seed(self, code: str, qty: int, avg: int) -> None:
        """시작 보유(initial_position)를 브로커 잔고에 반영한다."""
        if qty <= 0:
            return
        st = self._hold.setdefault(code, [0, 0])
        total = st[0] + qty
        st[1] = round((st[0] * st[1] + qty * avg) / total) if total else 0
        st[0] = total

    # --- tick 진행 (스펙 §4.1 의 1·2단계) ---

    def advance(self, price: int) -> list[Fill]:
        """(1)현재가 갱신 → (2)잔류주문 중 조건 만족분 체결. 새 체결 목록 반환.

        신규 주문은 여기서 만들어지지 않으므로 '같은 tick 자기체결'이 원천 차단된다
        (신규 주문은 submit_order로 이 tick의 3단계에서 book에 들어가고, 다음 advance부터 판정).
        """
        self.current_price = price
        new_fills: list[Fill] = []
        remaining: list[Order] = []
        for o in self.book:
            if self._matches(o, price):
                f = self._apply_fill(o, o.price)   # 지정가는 주문가로 체결
                new_fills.append(f)
            else:
                remaining.append(o)
        self.book = remaining
        return new_fills

    @staticmethod
    def _matches(o: Order, price: int) -> bool:
        if o.action == Action.BUY:
            return price <= o.price
        return price >= o.price

    # --- 주문 접수 (스펙 §4.1 의 3단계) ---

    def submit_order(self, code: str, action: Action, qty: int,
                     price: int | None, order_type: OrderType) -> str:
        """주문 접수. 시장가는 현재가로 즉시 체결, 지정가는 오더북에 잔류."""
        self._seq += 1
        ord_no = str(self._seq)
        if order_type == OrderType.MARKET:
            o = Order(ord_no, code, action, qty, self.current_price, order_type)
            self._orders[ord_no] = o                    # 체결확인 조회용 원본 등록
            self._apply_fill(o, self.current_price)     # 접수=체결
        else:
            o = Order(ord_no, code, action, qty, int(price), order_type)
            self._orders[ord_no] = o                    # 체결확인 조회용 원본 등록
            self.book.append(o)
        return ord_no

    def cancel(self, ord_no: str) -> bool:
        before = len(self.book)
        self.book = [o for o in self.book if o.ord_no != ord_no]
        return len(self.book) != before

    # --- 체결 반영 ---

    def _apply_fill(self, o: Order, fill_price: int) -> Fill:
        st = self._hold.setdefault(o.code, [0, 0])
        qty, avg = st
        if o.action == Action.BUY:
            filled = o.qty
            new_qty = qty + o.qty
            st[1] = round((qty * avg + o.qty * fill_price) / new_qty) if new_qty else 0
            st[0] = new_qty
        else:  # SELL: 수량 감소, 평단 유지(실현손익은 트레이더/DB 소관)
            # 보유수량을 초과하는 매도는 '유령 체결'로 기록하지 않는다.
            # 실제 체결(=보유 감소)된 수량만 Fill 로 남겨, 브로커 잔고가 없는
            # 물량을 팔았다고 성공 처리해 DB↔브로커 갭을 가리는 일을 막는다.
            # (부분체결 모델링이 아니라, 존재하지 않는 물량의 매도 은폐를 차단하는 방어.)
            filled = min(o.qty, qty)
            st[0] = qty - filled
            if st[0] == 0:
                st[1] = 0
        f = Fill(o.ord_no, o.code, o.action, filled, fill_price)
        self.fills.append(f)
        return f

    # --- 조회 ---

    def balance(self) -> list[Holding]:
        """실제 체결분만 반영한 보유 목록."""
        return [Holding(code, st[0], st[1])
                for code, st in self._hold.items() if st[0] > 0]

    def resting_orders(self) -> list[Order]:
        return list(self.book)

    def order_status(self) -> list[OrderStatus]:
        """접수된 전 주문을 OrderStatus 로 반환(날짜 인자 없음 — 트레이더가 무시).

        - 오더북 잔류(미체결): filled_qty=0, remain_qty=주문수량, status='미체결'.
        - 체결분: filled_qty=체결수량, remain_qty=주문수량-체결수량, fill_price=체결가.
        취소되어 사라진 주문은 목록에 없다(트레이더가 '조회에서 사라짐'으로 처리).
        """
        resting_ids = {o.ord_no for o in self.book}
        filled: dict[str, list[int]] = {}   # ord_no -> [체결수량합, 마지막체결가]
        for f in self.fills:
            acc = filled.setdefault(f.ord_no, [0, f.price])
            acc[0] += f.qty
            acc[1] = f.price
        out: list[OrderStatus] = []
        for ord_no, o in self._orders.items():
            if ord_no in resting_ids:
                out.append(OrderStatus(
                    ordr_dt="", ord_no=ord_no, stock_code=o.code,
                    order_qty=o.qty, filled_qty=0, fill_price=0,
                    remain_qty=o.qty, status_code="0", status_name="미체결",
                    reject_reason=""))
            elif ord_no in filled:
                fqty, fprice = filled[ord_no]
                out.append(OrderStatus(
                    ordr_dt="", ord_no=ord_no, stock_code=o.code,
                    order_qty=o.qty, filled_qty=fqty, fill_price=fprice,
                    remain_qty=max(o.qty - fqty, 0), status_code="1",
                    status_name="체결", reject_reason=""))
        return out

    def buy_fill_count(self) -> int:
        return sum(1 for f in self.fills if f.action == Action.BUY)

    def sell_fill_count(self) -> int:
        return sum(1 for f in self.fills if f.action == Action.SELL)
