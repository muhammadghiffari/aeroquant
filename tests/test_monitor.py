"""Watching and closing, without any model."""

from datetime import datetime, timedelta, timezone

import pytest

from evaluation.store import OrderRecord, SqliteCyclePersistence
from execution.broker import BrokerSnapshotUnavailable
from execution.monitor import PositionMonitor
from execution.sim_broker import SimBroker, SimEvent
from tests.test_sim_broker import LONG, SHORT, spread

NOW = datetime(2026, 10, 6, 14, 30, tzinfo=timezone.utc)
DEADLINE = datetime(2026, 10, 9, 20, tzinfo=timezone.utc)


class Market:
    """One opened put spread, sold for 0.48, and a clock and prices that the test moves."""

    def __init__(self, tmp_path, script=(), quantity=2):
        self.now, self.quotes = NOW, {SHORT: (1.00, 1.02), LONG: (0.50, 0.52)}
        self.store = SqliteCyclePersistence(tmp_path / "a.db")
        self.broker = SimBroker([SimEvent(**e) for e in script], quotes=lambda: self.quotes, clock=lambda: self.now)
        self.store.save_order(OrderRecord(
            account_id="PA-SIM", client_order_id="open-1", cycle_id="c1", purpose="open", quantity=quantity,
            legs=[(SHORT, "SELL", 1), (LONG, "BUY", 1)], limit_price=-0.45, created_at=NOW,
            expires_at=NOW + timedelta(minutes=5),
        ))
        try:
            self.broker.submit_order(spread(quantity), "open-1")
        except (ValueError, ConnectionError):
            pass

    def look(self, short=None, long=None, at=None):
        if short is not None:
            self.quotes = {SHORT: (short, short), LONG: (long, long)}
        self.now = at or self.now + timedelta(minutes=6)
        return PositionMonitor(self.broker, self.store, clock=lambda: self.now).run_once()

    @property
    def held(self):
        return {p.symbol: p.quantity for p in self.broker.get_positions()}

    @property
    def closes(self):
        return [o for o in self.store.orders("PA-SIM") if o.purpose == "close"]

    @property
    def texts(self):
        return " | ".join(e["text"] for e in self.store.events("PA-SIM", "c1"))


@pytest.fixture
def market(tmp_path):
    return Market(tmp_path)


def test_a_position_inside_its_limits_is_left_alone(market):
    assert market.look(0.90, 0.50) is True  # costs 0.40
    assert market.held == {SHORT: -2, LONG: 2} and market.closes == []


def test_take_profit(market):
    assert market.look(0.40, 0.20) is False  # costs 0.20, less than half of 0.48
    assert market.held == {} and market.closes[0].reason == "take_profit"
    assert "$56.00" in market.texts  # (0.48 - 0.20) x 100 x 2


def test_stop_loss(market):
    assert market.look(2.00, 0.90) is False  # costs 1.10; loss 0.62 is more than 1.25 x 0.48
    assert market.held == {} and market.closes[0].reason == "stop_loss"


def test_the_close_is_one_order_for_all_legs(market):
    market.look(0.40, 0.20)
    assert len(market.closes) == 1
    assert market.closes[0].legs == [(SHORT, "BUY", 1), (LONG, "SELL", 1)]


@pytest.mark.parametrize(("hours", "closed"), [(25.1, False), (25, True), (2, True)])
def test_forced_close_before_expiry(market, hours, closed):
    market.look(0.90, 0.50, at=DEADLINE - timedelta(hours=hours))
    assert (market.held == {}) is closed
    if closed:
        assert market.closes[0].reason == "forced_close"


def test_a_partial_fill_is_closed_with_the_filled_size(tmp_path):
    market = Market(tmp_path, [{"kind": "partial", "quantity": 1}], quantity=3)
    market.look(0.90, 0.50)
    assert market.store.orders("PA-SIM")[0].filled_qty == 1
    market.look(0.40, 0.20)
    assert market.closes[0].quantity == 1 and market.held == {}


def test_an_order_that_is_not_filled_is_cancelled_and_is_no_position(tmp_path):
    market = Market(tmp_path, [{"kind": "no_fill"}])
    assert market.look(0.90, 0.50) is False
    assert market.store.orders("PA-SIM")[0].status == "canceled" and market.closes == []


def test_an_order_that_never_arrived_is_given_up_after_its_time(tmp_path):
    market = Market(tmp_path, [{"kind": "lost_before"}])
    assert market.look(0.90, 0.50) is False
    assert market.store.orders("PA-SIM")[0].status == "not_sent"


def test_an_unfilled_forced_close_is_cancelled_and_tried_again(tmp_path):
    market = Market(tmp_path, [{"kind": "fill"}, {"kind": "no_fill"}])
    market.look(0.90, 0.50, at=DEADLINE - timedelta(hours=5))
    assert market.held != {}
    market.look()
    assert market.held == {}
    assert [(o.client_order_id, o.status) for o in market.closes] == [
        ("open-1-close-1", "canceled"), ("open-1-close-2", "filled")]
    assert market.closes[1].limit_price > market.closes[0].limit_price


def test_a_partly_filled_close_goes_on_with_the_rest(tmp_path):
    market = Market(tmp_path, [{"kind": "fill"}, {"kind": "partial", "quantity": 1}])
    market.look(0.40, 0.20)
    assert market.held == {SHORT: -1, LONG: 1}
    market.look()
    assert market.closes[1].quantity == 1 and market.held == {}


@pytest.mark.parametrize("lost", ["lost_before", "lost_after"])
def test_a_lost_connection_while_closing_never_closes_twice(tmp_path, lost):
    market = Market(tmp_path, [{"kind": "fill"}, {"kind": lost}])
    market.look(0.40, 0.20)
    market.look()
    assert market.held == {} and [o.client_order_id for o in market.closes] == ["open-1-close-1"]


def test_without_a_price_nothing_is_sent_and_it_is_tried_again(market):
    market.quotes = {SHORT: (0.40, 0.40)}
    assert market.look(at=DEADLINE - timedelta(hours=5)) is True
    assert market.closes == [] and "No price for" in market.texts
    market.look(0.40, 0.20)
    assert market.held == {}


def test_an_error_that_lasts_is_noted_once(market):
    market.quotes = {}
    for _ in range(3):
        market.look(at=market.now + timedelta(minutes=1))
    assert market.texts.count("No price for") == 1


def test_nothing_is_sent_while_the_market_is_closed(market):
    market.look(0.90, 0.50, at=DEADLINE - timedelta(hours=8))  # 08:00 in New York
    assert market.closes == [] and market.held != {}


def test_a_broker_that_does_not_answer_is_no_reason_to_forget_the_position(market, monkeypatch):
    def fail():
        raise BrokerSnapshotUnavailable("offline")
    monkeypatch.setattr(market.broker, "get_positions", fail)
    assert market.look() is True
    assert "did not answer" in market.texts


def test_a_position_this_program_did_not_open_is_closed_before_expiry(market):
    other = "XSP261009C00610000"
    market.quotes[other] = (0.30, 0.32)
    market.broker._state["held"][other] = -1
    market.look(at=NOW + timedelta(hours=1))
    assert market.held[other] == -1
    market.look(at=DEADLINE - timedelta(hours=5))
    assert market.held == {}
    assert "stray-" + other + "-close-1" in [o.client_order_id for o in market.closes]


def test_a_position_closed_by_hand_is_not_closed_again(market):
    market.look()
    market.broker._state["held"] = {}
    assert market.look(at=DEADLINE - timedelta(hours=5)) is False
    assert market.closes == [] and "outside this program" in market.texts


def test_a_close_accepts_at_least_one_cent_beyond_each_price(market):
    # 5% of a $0.05 option is less than the smallest step in price. Middle prices 0.055 and 0.005.
    market.quotes = {SHORT: (0.05, 0.06), LONG: (0.00, 0.01)}
    market.look()
    assert market.held == {} and market.closes[0].limit_price == 0.07  # 0.065 - 0, whole cents
