"""
Watches orders and positions and closes them. It never asks a model.

Each pass reads the broker first. A position is what the broker filled, not what was sent.
A close has a client ID that stays the same until the broker says that order is finished, so
a lost answer or a restart cannot close a position twice.

The broker's list of positions can be older than its orders. If the two do not fit together,
nothing is decided until that has lasted for some minutes.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from datetime import datetime, timedelta

from alpaca.trading.enums import OrderClass, OrderSide, PositionIntent, TimeInForce
from alpaca.trading.requests import LimitOrderRequest, OptionLegRequest

from data_engine.market_time import FORCE_CLOSE_BEFORE, in_session, market_date
from evaluation.store import OrderRecord, SqliteCyclePersistence
from execution.broker import FINAL_STATUSES, AlpacaBroker, BrokerPosition, option_details
from execution.force_close_guard import ForceCloseGuard, ShortLegPosition
from execution.order_dispatcher import CloseOrderDispatcher
from orchestrator.boundaries import DefaultExitPolicy

logger = logging.getLogger("aeroquant.monitor")

CLOSE_ORDER_LIFETIME = timedelta(minutes=5)
MISMATCH_MUST_LAST = timedelta(minutes=5)
LAST_CALL = timedelta(hours=1)  # before the last trading moment: from then on an unfilled close needs a person
FINISHED = {status.value for status in FINAL_STATUSES} | {"not_sent", "not_found", "closed_elsewhere"}


class PositionMonitor:
    def __init__(self, broker: AlpacaBroker, store: SqliteCyclePersistence, *, clock: Callable[[], datetime]) -> None:
        self._broker, self._store, self._clock = broker, store, clock
        self._policy = DefaultExitPolicy()
        self._mismatch_since: dict[tuple, tuple[datetime, object]] = {}
        self._shown: set[tuple[str, str]] = set()  # what this process has logged already
        self._failed = False

    def run_once(self) -> bool:
        """One pass. Returns True while an order or a position still needs watching."""
        self._failed = False
        try:
            for order in self._orders():
                if order.status not in FINISHED:
                    self._attempt(order.cycle_id, lambda order=order: self._refresh(order))
            positions = {p.symbol: p for p in self._broker.get_positions() if p.position_type}
            self._close_spreads(positions)
            self._close_strays(positions)
            working = any(order.status not in FINISHED for order in self._orders())
            return self._failed or working or bool(self._held()) or any(
                p.position_type for p in self._broker.get_positions())
        except Exception as exc:  # noqa: BLE001 — whatever went wrong, the next pass tries again
            logger.exception("monitor pass failed")
            self._event(self._last_cycle(), "error", f"The broker did not answer; trying again: {exc}")
            return True

    def _attempt(self, cycle_id: str, action: Callable[[], object]) -> None:
        """A fault with one order or position must not stop the closing of the others."""
        try:
            action()
        except Exception as exc:  # noqa: BLE001 — noted, and tried again in the next pass
            logger.exception("one step of the monitor failed")
            self._failed = True
            self._event(cycle_id, "error", f"One order or position failed; trying again: {exc}")

    # --- orders -----------------------------------------------------------------------

    def _refresh(self, order: OrderRecord) -> OrderRecord:
        """Bring one saved order up to date. An order past its time is cancelled."""
        now = self._clock()
        order_id = order.broker_order_id or self._broker.find_order_by_client_order_id(order.client_order_id)
        if order_id is None:
            if order.purpose == "open" and now >= order.expires_at:
                order = order.model_copy(update={"status": "not_sent"})
                self._store.save_order(order)
                self._event(order.cycle_id, "order", "The order never reached the broker and has expired")
            return order

        found = self._broker.get_order(order_id)
        if found and found.status not in FINAL_STATUSES and now >= order.expires_at:
            self._broker.cancel_order(order_id)
            found = self._broker.get_order(order_id)
        if found is None and now >= order.expires_at:
            order = order.model_copy(update={"status": "not_found"})
            self._store.save_order(order)
            self._event(order.cycle_id, "error", f"The broker does not know the order {order_id} any more")
            return order
        if found is None:
            raise LookupError(f"the broker does not know order {order_id}")
        before, order = order, order.model_copy(update={
            "broker_order_id": order_id, "status": found.status.value,
            "filled_qty": found.filled_qty, "filled_price": found.filled_avg_price,
        })
        if order != before:
            self._store.save_order(order)
        if (order.status, order.filled_qty) != (before.status, before.filled_qty):
            self._event(order.cycle_id, "order", self._describe(order))
        if order.filled_qty != before.filled_qty:
            for symbol, _, _ in order.legs:  # the list of positions may not show this fill yet
                self._mismatch_since.pop(("leg", symbol), None)
        return order

    def _describe(self, order: OrderRecord) -> str:
        name = "Opening order" if order.purpose == "open" else f"Closing order ({order.reason.replace('_', ' ')})"
        text = f"{name}: {order.status.replace('_', ' ')}, {order.filled_qty} of {order.quantity} filled"
        if not order.filled_qty or order.filled_price is None:
            return text
        verb = "received" if order.filled_price < 0 else "paid"
        text += f", {verb} ${abs(order.filled_price):.2f} per share"
        opened = next((o for o in self._orders() if o.client_order_id == order.parent), None)
        if opened and opened.filled_price is not None:
            result = -(opened.filled_price + order.filled_price) * 100 * order.filled_qty
            text += f"; result {'-' if result < 0 else ''}${abs(result):,.2f} before fees"
        return text

    # --- positions this program opened ------------------------------------------------

    def _held(self) -> dict[str, tuple[OrderRecord, int]]:
        """Opened spreads that are not fully closed, with the number of spreads left."""
        orders, held = self._orders(), {}
        for opened in orders:
            closed = sum(o.filled_qty for o in orders if o.parent == opened.client_order_id)
            if opened.purpose == "open" and opened.filled_qty > closed and opened.status != "closed_elsewhere":
                held[opened.client_order_id] = (opened, opened.filled_qty - closed)
        return held

    def _expected(self) -> dict[str, int]:
        expected: dict[str, int] = {}
        for opened, quantity in self._held().values():
            for symbol, side, ratio in opened.legs:
                expected[symbol] = expected.get(symbol, 0) + (1 if side == "BUY" else -1) * ratio * quantity
        return expected

    def open_contracts(self) -> int:
        """Open trades, counted in contracts. Every sold leg that no trade here explains counts on its own."""
        expected = self._expected()
        unknown = sum(
            max(0, expected.get(p.symbol, 0) - p.quantity) for p in self._broker.get_positions() if p.quantity < 0)
        return sum(quantity for _, quantity in self._held().values()) + unknown

    def _lasts(self, key: tuple, what: object = None) -> bool:
        """True if the broker's list has differed in the same way for some minutes."""
        since, before = self._mismatch_since.get(key, (None, None))
        if since is None or before != what:
            since = self._clock()
            self._mismatch_since[key] = (since, what)
        return self._clock() - since >= MISMATCH_MUST_LAST

    def symbols_in_use(self) -> set[str]:
        """Contracts that are held, or that an order may still open or close."""
        orders = [o for o in self._orders() if o.status not in FINISHED]
        orders += [opened for opened, _ in self._held().values()]
        return {p.symbol for p in self._broker.get_positions()} | {leg[0] for o in orders for leg in o.legs}

    def _close_spreads(self, positions: dict[str, BrokerPosition]) -> None:
        expected = self._expected()
        for opened, quantity in self._held().values():
            closes = [o for o in self._orders() if o.parent == opened.client_order_id]
            missing = [
                symbol for symbol, _, _ in opened.legs
                if symbol not in positions or positions[symbol].quantity * expected[symbol] < expected[symbol] ** 2
            ]
            if not missing and any(o.reason == "forced_close" for o in closes):
                self._last_call(opened.cycle_id, _names(opened), _deadline(opened))
            if opened.status not in FINISHED or any(o.status not in FINISHED | {"saved"} for o in closes):
                continue  # an order is still working
            if missing:
                listed = {symbol: positions[symbol].quantity if symbol in positions else 0 for symbol, _, _ in opened.legs}
                if self._lasts(("spread", opened.client_order_id), listed):
                    self._attempt(opened.cycle_id, lambda job=(opened, closes, listed): self._let_go(*job))
                continue
            self._mismatch_since.pop(("spread", opened.client_order_id), None)
            self._attempt(opened.cycle_id, lambda job=(opened, quantity, closes, positions): self._close_spread(*job))

    def _let_go(self, opened: OrderRecord, closes: list[OrderRecord], listed: dict[str, int]) -> None:
        """The broker does not list this position any more."""
        # The closing order goes first: after a stop in between, the next start still finds the opening.
        for order in closes:
            if order.status == "saved" and not self._never_arrived(order):
                return
        self._store.save_order(opened.model_copy(update={"status": "closed_elsewhere"}))
        # What is left was listed like this for the whole wait, so it does not wait a second time.
        since, _ = self._mismatch_since[("spread", opened.client_order_id)]
        expected = self._expected()
        for symbol, quantity in listed.items():
            self._mismatch_since[("leg", symbol)] = (since, quantity - expected.get(symbol, 0))
        if not self._expired(opened):
            self._event(opened.cycle_id, "position", "The position was changed outside this program")

    def _expired(self, opened: OrderRecord) -> bool:
        """No position may reach expiry. If one does, somebody has to know."""
        expiry = _deadline(opened)
        if self._clock() < expiry:
            return False
        self._event(opened.cycle_id, "position", f"The options expired on {expiry.day} {expiry:%B %Y} or were closed "
                    "elsewhere before this program closed them; the broker has the result", logging.CRITICAL)
        return True

    def _never_arrived(self, order: OrderRecord) -> bool:
        """Give up a closing order that is not needed any more, unless the broker knows it after all."""
        if self._broker.find_order_by_client_order_id(order.client_order_id) is not None:
            return False
        self._store.save_order(order.model_copy(update={"status": "not_sent"}))
        self._event(order.cycle_id, "order", "The closing order never reached the broker and is not needed any more")
        return True

    def _close_spread(
        self, opened: OrderRecord, quantity: int, closes: list[OrderRecord], positions: dict[str, BrokerPosition]
    ) -> None:
        now = self._clock()
        if self._expired(opened):
            return
        forced = now >= _deadline(opened) - FORCE_CLOSE_BEFORE
        marks = {symbol: positions[symbol].mark_price if symbol in positions else None for symbol, _, _ in opened.legs}
        for symbol, mark in marks.items():
            if mark is None or not math.isfinite(mark):
                if forced and in_session(now):
                    self._cannot_close(opened.cycle_id, f"No price for {symbol}", _names(opened))
                else:
                    self._event(opened.cycle_id, "error", f"No price for {symbol}: nothing is sent, trying again")
                return
        if forced:
            reason = "forced_close"
        elif opened.filled_price is None:
            self._event(opened.cycle_id, "error", "The broker gave no opening price: only the forced close will run")
            return
        else:
            cost = sum((1 if side == "SELL" else -1) * ratio * marks[symbol] for symbol, side, ratio in opened.legs)
            close, reason = self._policy.should_close(entry_credit=-opened.filled_price, cost_to_close=cost)
            if not close:
                return
        if not self._may_send(opened.cycle_id, forced, _names(opened)):
            return

        # An order the broker never confirmed is sent again with the same ID, never with a new one.
        number = len(closes) + (0 if any(o.status == "saved" for o in closes) else 1)
        tries = number if forced else 1
        limit = sum(
            ratio * _worst_price(marks[symbol], tries, buy=True) if side == "SELL"
            else -ratio * _worst_price(marks[symbol], tries, buy=False)
            for symbol, side, ratio in opened.legs
        )
        order = OrderRecord(
            account_id=opened.account_id, client_order_id=f"{opened.client_order_id}-close-{number}",
            cycle_id=opened.cycle_id, purpose="close", parent=opened.client_order_id, reason=reason,
            quantity=quantity, limit_price=max(0.01, math.ceil(round(limit * 100, 6)) / 100),
            legs=[(symbol, "BUY" if side == "SELL" else "SELL", ratio) for symbol, side, ratio in opened.legs],
            created_at=now, expires_at=now + CLOSE_ORDER_LIFETIME,
        )
        self._store.save_order(order)
        try:
            self._broker.submit_order(_closing_request(order), order.client_order_id)
        except Exception as exc:  # noqa: BLE001 — the order may have arrived all the same
            self._event(order.cycle_id, "error", f"Sending the closing order failed: {exc}")
        self._refresh(order)

    # --- positions this program does not know -----------------------------------------

    def _close_strays(self, positions: dict[str, BrokerPosition]) -> None:
        orders, now = self._orders(), self._clock()
        moving = {leg[0] for order in orders if order.status not in FINISHED | {"saved"} for leg in order.legs}
        # Read again: the spreads above may just have been closed.
        positions = {p.symbol: p for p in self._broker.get_positions() if p.position_type}
        expected, strays, short_ends = self._expected(), [], []
        # Sold in a trade that was changed outside this program: what protected it may be gone.
        sold = {leg[0]: order.cycle_id for order in orders if order.status == "closed_elsewhere"
                for leg in order.legs if leg[1] == "SELL"}
        for symbol, position in positions.items():
            extra = position.quantity - expected.get(symbol, 0)
            expired = now >= position.expiration
            if extra < 0 and not expired:
                short_ends.append(position.expiration)
            earlier = [order for order in orders if order.parent == f"stray-{symbol}"]
            if extra and earlier and earlier[-1].status != "filled":
                self._last_call(self._last_cycle(), symbol, position.expiration)
            if not extra:
                self._mismatch_since.pop(("leg", symbol), None)
            elif symbol not in moving and self._lasts(("leg", symbol), extra):
                if expired:
                    self._event(self._last_cycle(), "position", f"The option {symbol} expired before it was closed; "
                                "the broker has the result", logging.CRITICAL)
                    continue
                strays.append(ShortLegPosition(
                    leg_id=symbol, symbol=symbol, position_type=position.position_type, strike=position.strike,
                    expiration=position.expiration, quantity=extra, mark_price=position.mark_price,
                ))
        for order in orders:
            if order.status == "saved" and order.parent.startswith("stray-"):
                key, symbol = ("gone", order.client_order_id), order.legs[0][0]
                if symbol in positions and positions[symbol].quantity != expected.get(symbol, 0):
                    self._mismatch_since.pop(key, None)
                elif self._lasts(key):
                    self._attempt(order.cycle_id, lambda order=order: self._never_arrived(order))
        if not strays:
            return
        left_over = {leg.symbol: sold[leg.symbol] for leg in strays if leg.quantity < 0 and leg.symbol in sold}
        for symbol, cycle_id in left_over.items():
            self._event(cycle_id, "error", f"The trade was changed outside this program and {symbol} was left without "
                        "its protection: it is bought back now, or as soon as the market is open")
        names = ", ".join(sorted(leg.symbol for leg in strays if leg.symbol not in left_over))
        if names:
            self._event(self._last_cycle(), "position", f"Not opened by this program, closed before expiry: {names}")
        unpriced = {leg.symbol for leg in strays if leg.mark_price is None or not math.isfinite(leg.mark_price)}
        for leg in strays:
            due = leg.symbol in left_over or now >= leg.expiration - FORCE_CLOSE_BEFORE
            if leg.symbol in unpriced and due and in_session(now):
                self._cannot_close(left_over.get(leg.symbol, self._last_cycle()), f"No price for {leg.symbol}", leg.symbol)
        # Buy back what was sold first. What was bought may protect it, unless it ends before the sold one does.
        ready = [
            leg for leg in strays if leg.symbol not in unpriced
            and (leg.quantity < 0 or all(end > leg.expiration for end in short_ends))
        ]
        guard = ForceCloseGuard(dte_threshold_hours=FORCE_CLOSE_BEFORE / timedelta(hours=1))
        at_once = ForceCloseGuard(dte_threshold_hours=math.inf)
        for close in at_once.assess([leg for leg in ready if leg.symbol in left_over], now) + guard.assess(
            [leg for leg in ready if leg.symbol not in left_over], now
        ):
            cycle_id = left_over.get(close.symbol, self._last_cycle())
            if not self._may_send(cycle_id, True, close.symbol):
                return
            parent = f"stray-{close.symbol}"
            earlier = [o for o in orders if o.parent == parent]
            number = len(earlier) + (0 if any(o.status == "saved" for o in earlier) else 1)
            buy = close.action == "BUY_TO_CLOSE"
            close = close.model_copy(update={
                "idempotency_key": f"{parent}-close-{number}",
                "limit_price": _worst_price(positions[close.symbol].mark_price, number, buy=buy),
            })
            order = OrderRecord(
                account_id=self._broker.account_id, client_order_id=close.idempotency_key,
                cycle_id=cycle_id, purpose="close", parent=parent, reason="forced_close",
                quantity=close.quantity, limit_price=close.limit_price, created_at=now,
                legs=[(close.symbol, "BUY" if buy else "SELL", 1)],
                expires_at=now + CLOSE_ORDER_LIFETIME,
            )
            self._store.save_order(order)
            result = CloseOrderDispatcher(self._broker, clock=self._clock).dispatch(close)
            if result.error:
                self._event(order.cycle_id, "error", f"Sending the closing order failed: {result.error}")
            self._attempt(order.cycle_id, lambda order=order: self._refresh(order))

    # --- small helpers ----------------------------------------------------------------

    def _may_send(self, cycle_id: str, forced: bool, names: str) -> bool:
        """The broker knows the holidays. If it does not answer, a forced close goes by the clock alone."""
        answer, trading_hours = self._broker.is_market_open(), in_session(self._clock())
        if answer is None:
            return forced and trading_hours
        if forced and trading_hours and not answer:
            self._cannot_close(cycle_id, "Alpaca says that the market is closed", names)
        return answer

    def _cannot_close(self, cycle_id: str, why: str, names: str) -> None:
        self._ask_owner(cycle_id, f"{why}, so the forced close of {names} cannot be sent")

    def _last_call(self, cycle_id: str, names: str, expiry: datetime) -> None:
        """A forced close from an earlier pass is still not filled, and the time is nearly over."""
        if expiry - LAST_CALL <= self._clock() < expiry:
            self._ask_owner(cycle_id, f"The forced close of {names} is still not filled in the last hour of trading")

    def _ask_owner(self, cycle_id: str, problem: str) -> None:
        """Said once for each trading day, because a holiday may come before the last day."""
        today = market_date(self._clock())
        self._event(cycle_id, "error", f"{problem} on {today.day} {today:%B}. "
                    "Close the position by hand in Alpaca; this program keeps trying")

    def _orders(self) -> list[OrderRecord]:
        return self._store.orders(self._broker.account_id)

    def _last_cycle(self) -> str:
        orders = self._orders()
        return orders[-1].cycle_id if orders else "none"

    def _event(self, cycle_id: str, kind: str, text: str, level: int | None = None) -> None:
        if kind == "order" or (cycle_id, text) not in self._shown:  # after a restart it is shown again
            self._shown.add((cycle_id, text))
            logger.log(level or (logging.ERROR if kind == "error" else logging.INFO), "%s: %s", kind, text)
        if kind != "order" and any(e["text"] == text for e in self._store.events(self._broker.account_id, cycle_id)):
            return  # saved already; a fault that lasts must not fill the list
        self._store.add_event(self._broker.account_id, cycle_id, self._clock(), kind, text)


def _names(opened: OrderRecord) -> str:
    return ", ".join(symbol for symbol, _, _ in opened.legs)


def _deadline(opened: OrderRecord) -> datetime:
    """The last trading moment of the contracts that were sold."""
    return min(option_details(symbol)[0] for symbol, side, _ in opened.legs if side == "SELL")


def _worst_price(mark: float, tries: int, *, buy: bool) -> float:
    """5% or one cent beyond the middle price, whichever is more. Every new try adds the same again, up to ten."""
    step = min(tries, 10) * max(0.05 * mark, 0.01)
    return round(mark + step if buy else max(0.0, mark - step), 4)


def _closing_request(order: OrderRecord) -> LimitOrderRequest:
    return LimitOrderRequest(
        qty=order.quantity, limit_price=order.limit_price, time_in_force=TimeInForce.DAY,
        order_class=OrderClass.MLEG,
        legs=[
            OptionLegRequest(
                symbol=symbol, ratio_qty=ratio, side=OrderSide[side], position_intent=PositionIntent[f"{side}_TO_CLOSE"],
            )
            for symbol, side, ratio in order.legs
        ],
    )
