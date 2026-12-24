"""
A broker in memory, behind the same interface as the real one.

An order fills at once at the quoted prices (sell at the bid, buy at the ask) if its limit
allows it. A script can replace that with a partial fill, no fill, a refusal or a lost
connection, one event for each order sent.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Literal

from alpaca.trading.requests import LimitOrderRequest
from pydantic import BaseModel, ConfigDict, Field

from data_engine.market_time import in_session
from execution.broker import AccountSnapshot, AlpacaBroker, BrokerOrder, BrokerPosition, OrderStatus, option_details

OPEN = (OrderStatus.ACCEPTED, OrderStatus.PARTIALLY_FILLED)


class SimEvent(BaseModel):
    """What happens to one order."""
    model_config = ConfigDict(extra="forbid")

    kind: Literal["fill", "partial", "no_fill", "refuse", "lost_before", "lost_after"]
    quantity: int = Field(default=0, ge=0, description="Filled quantity for 'partial'")


class SimBroker(AlpacaBroker):
    def __init__(
        self,
        script: list[SimEvent],
        *,
        quotes: Callable[[], dict[str, tuple[float, float]]],
        clock: Callable[[], datetime],
        account_id: str = "PA-SIM",
        cash: float = 100_000.0,
        state_path: Path | None = None,
    ) -> None:
        self._script, self._quotes, self._clock = script, quotes, clock
        self._account_id, self._state_path = account_id, state_path
        self._state = {"cash": cash, "sent": 0, "orders": [], "held": {}}
        if state_path and state_path.exists():
            self._state = json.loads(state_path.read_text(encoding="utf-8"))

    @property
    def account_id(self) -> str:
        return self._account_id

    def submit_order(self, order_data: LimitOrderRequest, idempotency_key: str) -> str:
        if not isinstance(order_data, LimitOrderRequest) or order_data.limit_price is None:
            raise ValueError("refused: only limit orders are accepted")
        if self.find_order_by_client_order_id(idempotency_key):
            raise ValueError(f"refused: client order ID {idempotency_key} was used already")
        if any(self._expired(leg.symbol) for leg in order_data.legs or [order_data]):
            raise ValueError("refused: the option has expired")
        sent = self._state["sent"]
        event = self._script[sent] if sent < len(self._script) else SimEvent(kind="fill")
        self._state["sent"] += 1
        if event.kind in ("refuse", "lost_before"):
            self._save()
            if event.kind == "refuse":
                raise ValueError("refused by the simulated broker")
            raise ConnectionError("the connection was lost before the order arrived")

        quantity = int(order_data.qty)
        wanted = {"no_fill": 0, "partial": event.quantity}.get(event.kind, quantity)
        legs = [(leg.symbol, leg.side.value, int(leg.ratio_qty)) for leg in order_data.legs or []] or [
            (order_data.symbol, order_data.side.value, 1)
        ]
        price = self._price(legs)
        filled = wanted if price is not None and price <= self._signed_limit(order_data) + 1e-9 else 0
        order = {
            "order_id": f"sim-{len(self._state['orders']) + 1}",
            "client_order_id": idempotency_key,
            "status": "filled" if filled == quantity else "partially_filled" if filled else "accepted",
            "filled_qty": filled,
            "price": price if filled else None,
            "at": self._clock().isoformat(),
        }
        self._state["orders"].append(order)
        if filled:
            self._state["cash"] -= price * 100 * filled
            for symbol, side, ratio in legs:
                held = self._state["held"].get(symbol, 0) + (1 if side == "buy" else -1) * ratio * filled
                self._state["held"][symbol] = held
        self._save()
        if event.kind == "lost_after":
            raise ConnectionError("the connection was lost after the order arrived")
        return order["order_id"]

    @staticmethod
    def _signed_limit(order: LimitOrderRequest) -> float:
        """The most to pay; negative means the least to receive. A single sell has a plain price."""
        return -order.limit_price if not order.legs and order.side.value == "sell" else order.limit_price

    def _price(self, legs: list[tuple[str, str, int]]) -> float | None:
        """Net price for one spread, or None if a quote is missing."""
        quotes = self._quotes()
        if any(symbol not in quotes for symbol, _, _ in legs):
            return None
        return round(sum(
            ratio * (quotes[symbol][1] if side == "buy" else -quotes[symbol][0]) for symbol, side, ratio in legs
        ), 4)

    def _expired(self, symbol: str) -> bool:
        end = option_details(symbol)[0]
        return end is not None and self._clock() >= end

    def _save(self) -> None:
        if self._state_path:
            temporary = self._state_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(self._state, indent=1), encoding="utf-8")
            temporary.replace(self._state_path)

    def find_order_by_client_order_id(self, client_order_id: str) -> str | None:
        for order in self._state["orders"]:
            if order["client_order_id"] == client_order_id:
                return order["order_id"]
        return None

    def get_order(self, order_id: str) -> BrokerOrder | None:
        for order in self._state["orders"]:
            if order["order_id"] == order_id:
                at = datetime.fromisoformat(order["at"])
                return BrokerOrder(
                    order_id=order_id, client_order_id=order["client_order_id"], symbol=None,
                    status=OrderStatus(order["status"]), filled_qty=order["filled_qty"],
                    filled_avg_price=order["price"], created_at=at, updated_at=at,
                )
        return None

    def cancel_order(self, order_id: str) -> None:
        for order in self._state["orders"]:
            if order["order_id"] == order_id and OrderStatus(order["status"]) in OPEN:
                order["status"] = OrderStatus.CANCELLED.value
                self._save()

    def get_positions(self) -> list[BrokerPosition]:
        quotes, positions = self._quotes(), []
        for symbol, quantity in self._state["held"].items():
            # shortcut: the value of an expired option is not worked out, add it when a replay must go past expiry
            if quantity and not self._expired(symbol):
                mark = round(sum(quotes[symbol]) / 2, 4) if symbol in quotes else None
                expiration, strike, kind = option_details(symbol)
                positions.append(BrokerPosition(
                    symbol=symbol, quantity=quantity, side="long" if quantity > 0 else "short",
                    market_value=(mark or 0.0) * 100 * quantity, unrealized_pl=0.0, mark_price=mark,
                    expiration=expiration, strike=strike, position_type=kind,
                ))
        return positions

    def reconcile(self) -> dict:
        open_ids = [o["order_id"] for o in self._state["orders"] if OrderStatus(o["status"]) in OPEN]
        return {"positions": self.get_positions(), "open_order_ids": open_ids}

    def get_account(self) -> AccountSnapshot:
        cash = self._state["cash"]
        equity = cash + sum(position.market_value for position in self.get_positions())
        return AccountSnapshot(
            buying_power=cash, cash=cash, portfolio_value=equity, equity=equity, last_equity=equity,
            alpaca_account_id=self._account_id, timestamp=self._clock(),
        )

    def is_market_open(self) -> bool:
        return in_session(self._clock())
