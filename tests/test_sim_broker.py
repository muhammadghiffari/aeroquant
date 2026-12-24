"""The simulated broker and the real adapter must behave alike: every test runs on both.

The real adapter talks to a stand-in built from the SDK's own class, so a method that the
SDK does not have fails here, and the stand-in answers with the SDK's own models.
"""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import create_autospec
from uuid import UUID, uuid4

import pytest
from alpaca.common.exceptions import APIError
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import OrderClass, OrderSide, PositionIntent, TimeInForce
from alpaca.trading.models import Order, Position
from alpaca.trading.requests import LimitOrderRequest, MarketOrderRequest, OptionLegRequest

from execution.broker import AlpacaConcreteBroker, BrokerLookupError, OrderStatus
from execution.sim_broker import SimBroker, SimEvent

NOW = datetime(2026, 10, 6, 14, 30, tzinfo=timezone.utc)
SHORT, LONG = "XSP261009P00585000", "XSP261009P00580000"
QUOTES = {SHORT: (1.00, 1.02), LONG: (0.50, 0.52)}
NATURAL = -0.48  # sell at 1.00, buy at 0.52: a credit is negative


def spread(quantity=2, limit=-0.45, opening=True):
    sides = [(SHORT, OrderSide.SELL), (LONG, OrderSide.BUY)]
    if not opening:
        sides = [(SHORT, OrderSide.BUY), (LONG, OrderSide.SELL)]
    word = "OPEN" if opening else "CLOSE"
    return LimitOrderRequest(
        qty=quantity, limit_price=limit, time_in_force=TimeInForce.DAY, order_class=OrderClass.MLEG,
        legs=[OptionLegRequest(symbol=symbol, ratio_qty=1, side=side,
                               position_intent=PositionIntent[f"{side.name}_TO_{word}"]) for symbol, side in sides],
    )


def http_error(status):
    return APIError(json.dumps({"code": status, "message": "no"}),
                    SimpleNamespace(response=SimpleNamespace(status_code=status), request=None))


class AlpacaStandIn:
    """Answers like Alpaca, following the same script as SimBroker."""

    def __init__(self, script):
        self.script, self.orders, self.held = list(script), {}, {}

    def submit_order(self, order_data):
        event = self.script.pop(0) if self.script else SimEvent(kind="fill")
        if event.kind == "refuse" or any(o.client_order_id == order_data.client_order_id for o in self.orders.values()):
            raise http_error(422)
        if event.kind == "lost_before":
            raise ConnectionError("no route")
        filled = {"fill": order_data.qty, "lost_after": order_data.qty, "partial": event.quantity}.get(event.kind, 0)
        status = "filled" if filled == order_data.qty else "partially_filled" if filled else "accepted"

        def make(**fields):
            return Order(id=uuid4(), created_at=NOW, updated_at=NOW, submitted_at=NOW, time_in_force="day",
                         status=status, extended_hours=False, **fields)

        legs = []
        for leg in order_data.legs:
            bid, ask = QUOTES[leg.symbol]
            buy = leg.side == OrderSide.BUY
            self.held[leg.symbol] = self.held.get(leg.symbol, 0) + (1 if buy else -1) * int(leg.ratio_qty * filled)
            legs.append(make(client_order_id=str(uuid4()), order_class="mleg", symbol=leg.symbol, side=leg.side,
                             qty=str(order_data.qty), filled_qty=str(filled), ratio_qty=str(leg.ratio_qty),
                             filled_avg_price=str(ask if buy else bid) if filled else None))
        order = make(client_order_id=order_data.client_order_id, order_class="mleg", qty=str(order_data.qty),
                     filled_qty=str(filled), legs=legs)
        self.orders[order.id] = order
        if event.kind == "lost_after":
            raise ConnectionError("lost after sending")
        return order

    def get_order_by_id(self, order_id, filter=None):
        if UUID(str(order_id)) not in self.orders:
            raise http_error(404)
        return self.orders[UUID(str(order_id))]

    def get_order_by_client_id(self, client_id):
        for order in self.orders.values():
            if order.client_order_id == client_id:
                return order
        raise http_error(404)

    def cancel_order_by_id(self, order_id):
        order = self.get_order_by_id(order_id)
        if order.status.value in ("filled", "canceled"):
            raise http_error(422)
        self.orders[order.id] = Order(**(order.model_dump() | {"status": "canceled"}))

    def get_orders(self, filter=None):
        return [o for o in self.orders.values() if o.status.value in ("accepted", "partially_filled")]

    def get_all_positions(self):
        return [
            Position(asset_id=uuid4(), symbol=symbol, exchange="", asset_class="us_option", avg_entry_price="1",
                     qty=str(abs(quantity)), side="long" if quantity > 0 else "short", cost_basis="1",
                     market_value="1", unrealized_pl="1", current_price=str(sum(QUOTES[symbol]) / 2))
            for symbol, quantity in self.held.items() if quantity
        ]


def sim(script):
    return SimBroker(script, quotes=lambda: QUOTES, clock=lambda: NOW)


def alpaca(script):
    broker = AlpacaConcreteBroker("key", "secret", "https://paper-api.alpaca.markets", "PA123")
    stand_in, client = AlpacaStandIn(script), create_autospec(TradingClient, instance=True)
    for name in ("submit_order", "get_order_by_id", "get_order_by_client_id", "cancel_order_by_id",
                 "get_orders", "get_all_positions"):
        getattr(client, name).side_effect = getattr(stand_in, name)
    broker._sdk_client = client
    return broker


@pytest.fixture(params=[sim, alpaca], ids=["simulated", "alpaca"])
def connect(request):
    return request.param


def held(broker):
    return {position.symbol: position.quantity for position in broker.get_positions()}


def test_full_fill(connect):
    broker = connect([])
    order = broker.get_order(broker.submit_order(spread(), "a"))
    assert (order.status, order.filled_qty, order.client_order_id) == (OrderStatus.FILLED, 2, "a")
    assert order.filled_avg_price == pytest.approx(NATURAL)
    assert held(broker) == {SHORT: -2, LONG: 2}
    assert broker.get_positions()[0].mark_price == pytest.approx(1.01)


def test_partial_fill_gives_a_position_of_the_filled_size(connect):
    broker = connect([SimEvent(kind="partial", quantity=1)])
    order_id = broker.submit_order(spread(), "a")
    order = broker.get_order(order_id)
    assert (order.status, order.filled_qty) == (OrderStatus.PARTIALLY_FILLED, 1)
    assert held(broker) == {SHORT: -1, LONG: 1}
    broker.cancel_order(order_id)
    order = broker.get_order(order_id)
    assert (order.status, order.filled_qty) == (OrderStatus.CANCELLED, 1)
    assert held(broker) == {SHORT: -1, LONG: 1}


def test_an_accepted_order_without_a_fill_is_not_a_position(connect):
    broker = connect([SimEvent(kind="no_fill")])
    order_id = broker.submit_order(spread(), "a")
    order = broker.get_order(order_id)
    assert (order.status, order.filled_qty, order.filled_avg_price) == (OrderStatus.ACCEPTED, 0, None)
    assert held(broker) == {} and broker.reconcile()["open_order_ids"] == [order_id]
    broker.cancel_order(order_id)
    assert broker.get_order(order_id).status == OrderStatus.CANCELLED
    assert broker.reconcile()["open_order_ids"] == []


def test_a_refused_order_leaves_nothing_behind(connect):
    broker = connect([SimEvent(kind="refuse")])
    with pytest.raises(Exception, match="no|refused"):
        broker.submit_order(spread(), "a")
    assert broker.find_order_by_client_order_id("a") is None and held(broker) == {}


def test_connection_lost_after_the_order_was_accepted(connect):
    broker = connect([SimEvent(kind="lost_after")])
    with pytest.raises(ConnectionError):
        broker.submit_order(spread(), "a")
    assert broker.get_order(broker.find_order_by_client_order_id("a")).status == OrderStatus.FILLED


def test_connection_lost_before_the_order_arrived(connect):
    broker = connect([SimEvent(kind="lost_before")])
    with pytest.raises(ConnectionError):
        broker.submit_order(spread(), "a")
    assert broker.find_order_by_client_order_id("a") is None


def test_the_same_client_id_is_never_accepted_twice(connect):
    broker = connect([])
    broker.submit_order(spread(), "a")
    with pytest.raises(Exception, match="no|already"):
        broker.submit_order(spread(), "a")
    assert held(broker) == {SHORT: -2, LONG: 2}


def test_closing_brings_the_position_back_to_zero(connect):
    broker = connect([])
    broker.submit_order(spread(), "a")
    closing = broker.get_order(broker.submit_order(spread(limit=0.60, opening=False), "b"))
    assert closing.filled_avg_price == pytest.approx(0.52)  # buy at 1.02, sell at 0.50
    assert held(broker) == {}


def test_cancelling_a_finished_or_unknown_order_is_harmless(connect):
    broker = connect([])
    order_id = broker.submit_order(spread(), "a")
    broker.cancel_order(order_id)
    broker.cancel_order(str(uuid4()))
    assert broker.get_order(order_id).status == OrderStatus.FILLED


def test_an_unknown_order_is_none(connect):
    assert connect([]).get_order(str(uuid4())) is None


# --- only the simulated broker ---------------------------------------------------------


def test_an_order_is_not_filled_beyond_its_limit():
    broker = sim([])
    order = broker.get_order(broker.submit_order(spread(limit=-0.49), "a"))
    assert (order.status, order.filled_qty) == (OrderStatus.ACCEPTED, 0)


def test_an_order_is_not_filled_without_a_quote():
    broker = SimBroker([], quotes=lambda: {SHORT: (1.00, 1.02)}, clock=lambda: NOW)
    order = broker.get_order(broker.submit_order(spread(), "a"))
    assert (order.status, order.filled_qty) == (OrderStatus.ACCEPTED, 0)


def test_market_orders_are_refused():
    with pytest.raises(ValueError, match="limit"):
        sim([]).submit_order(MarketOrderRequest(symbol=SHORT, qty=1, side="sell", time_in_force="day"), "a")


def test_the_state_file_brings_everything_back(tmp_path):
    def start():
        return SimBroker([SimEvent(kind="fill"), SimEvent(kind="no_fill")], quotes=lambda: QUOTES,
                         clock=lambda: NOW, state_path=tmp_path / "broker.json")

    first = start()
    order_id = first.submit_order(spread(), "a")
    second = start()
    assert held(second) == {SHORT: -2, LONG: 2}
    assert second.get_order(order_id).filled_qty == 2
    third_order = second.submit_order(spread(), "b")  # the script goes on; it does not start again
    assert second.get_order(third_order).status == OrderStatus.ACCEPTED


def test_the_market_is_open_in_new_york_hours_only():
    clock = SimpleNamespace(now=NOW)
    broker = SimBroker([], quotes=dict, clock=lambda: clock.now)
    assert broker.is_market_open()
    clock.now += timedelta(hours=8)
    assert not broker.is_market_open()


@pytest.mark.parametrize(("late", "gone"), [(-1, False), (0, True)])
def test_an_option_ends_at_its_last_trading_moment(late, gone):
    clock = SimpleNamespace(now=NOW)
    broker = SimBroker([], quotes=lambda: QUOTES, clock=lambda: clock.now)
    broker.submit_order(spread(), "a")
    clock.now = datetime(2026, 10, 9, 20, tzinfo=timezone.utc) + timedelta(seconds=late)
    assert (held(broker) == {}) is gone
    if gone:
        with pytest.raises(ValueError, match="refused: the option has expired"):
            broker.submit_order(spread(limit=0.60, opening=False), "b")
        assert broker.find_order_by_client_order_id("b") is None


# --- only the real adapter -------------------------------------------------------------


@pytest.mark.parametrize(("address", "account"), [
    ("https://api.alpaca.markets", "PA123"),
    ("https://paper-api.alpaca.markets.example.com", "PA123"),
    ("http://paper-api.alpaca.markets", "PA123"),
    ("", "PA123"),
    ("https://paper-api.alpaca.markets", "123456789"),
    ("https://paper-api.alpaca.markets", ""),
])
def test_a_live_address_or_account_stops_with_an_error(address, account):
    with pytest.raises(ValueError, match="paper"):
        AlpacaConcreteBroker("key", "secret", address, account)


def test_keys_of_another_account_stop_with_an_error():
    broker = alpaca([])
    broker._sdk_client.get_account.side_effect = None
    broker._sdk_client.get_account.return_value = SimpleNamespace(
        account_number="987654321", buying_power="1", cash="1", portfolio_value="1", equity="1", last_equity="1")
    with pytest.raises(ValueError, match="paper"):
        broker.get_account()


def test_a_failed_lookup_is_not_the_same_as_not_found():
    broker = alpaca([])
    broker._sdk_client.get_order_by_id.side_effect = http_error(500)
    with pytest.raises(BrokerLookupError):
        broker.get_order(str(uuid4()))


def test_every_status_the_sdk_knows_is_understood():
    from alpaca.trading.enums import OrderStatus as SdkStatus
    assert {status.value for status in SdkStatus} <= {status.value for status in OrderStatus}


def test_a_real_position_reaches_the_forced_close():
    from execution.scheduler import BrokerPositionTracker
    broker, tracker = alpaca([]), BrokerPositionTracker()
    broker.submit_order(spread(), "a")
    tracker.reconcile_from_broker(broker, NOW)
    (leg,) = tracker.get_short_legs_for_force_close()
    assert (leg.symbol, leg.quantity) == (SHORT, -2)
    assert leg.mark_price == pytest.approx(1.01)
    assert leg.expiration == datetime(2026, 10, 9, 20, tzinfo=timezone.utc)
