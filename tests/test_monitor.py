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
        self.monitor = PositionMonitor(self.broker, self.store, clock=lambda: self.now)
        try:
            self.broker.submit_order(spread(quantity), "open-1")
        except (ValueError, ConnectionError):
            pass

    def look(self, short=None, long=None, at=None):
        if short is not None:
            self.quotes = {SHORT: (short, short), LONG: (long, long)}
        self.now = at or self.now + timedelta(minutes=6)
        return self.monitor.run_once()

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


def test_the_price_of_a_forced_close_stops_rising_after_ten_tries(tmp_path):
    market = Market(tmp_path, [{"kind": "fill"}] + [{"kind": "no_fill"}] * 12)
    for step in range(12):
        market.look(0.90, 0.50, at=DEADLINE - timedelta(hours=6) + timedelta(minutes=6 * step))
    limits = [o.limit_price for o in market.closes]
    assert len(limits) == 12 and limits[:10] == sorted(set(limits[:10]))
    assert limits[9:] == [1.10] * 3  # 0.90 x 1.5 - 0.50 x 0.5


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
    market.look()  # seen for the first time: the broker's list may only be late
    assert market.look(at=DEADLINE - timedelta(hours=5)) is False
    assert market.closes == [] and "outside this program" in market.texts


def test_a_close_accepts_at_least_one_cent_beyond_each_price(market):
    # 5% of a $0.05 option is less than the smallest step in price. Middle prices 0.055 and 0.005.
    market.quotes = {SHORT: (0.05, 0.06), LONG: (0.00, 0.01)}
    market.look()
    assert market.held == {} and market.closes[0].limit_price == 0.07  # 0.065 - 0, whole cents


# --- the broker's list of positions is behind its orders ------------------------------------


def test_a_late_list_after_opening_does_not_lose_the_position(market, monkeypatch):
    monkeypatch.setattr(market.broker, "get_positions", lambda: [])
    assert market.look(0.90, 0.50, at=NOW + timedelta(seconds=30)) is True
    monkeypatch.undo()
    assert market.look(0.40, 0.20, at=NOW + timedelta(seconds=60)) is False
    assert [o.reason for o in market.closes] == ["take_profit"] and market.held == {}


def test_a_late_list_after_closing_closes_nothing_twice(market, monkeypatch):
    market.look(0.90, 0.50)
    before = market.broker.get_positions()
    monkeypatch.setattr(market.broker, "get_positions", lambda: before)
    closing = DEADLINE - timedelta(hours=5)
    for seconds in (0, 30, 60):
        assert market.look(at=closing + timedelta(seconds=seconds)) is True
    monkeypatch.undo()
    assert market.look(at=closing + timedelta(seconds=90)) is False
    assert market.held == {} and [o.client_order_id for o in market.closes] == ["open-1-close-1"]


def test_a_late_list_after_closing_a_leg_closes_nothing_twice(market, monkeypatch):
    """The leg was already known as unknown for a long time, so only its own fill can start a new wait."""
    other = "XSP261009C00610000"
    market.look(0.40, 0.20)
    market.broker._state["held"], market.quotes = {other: -1}, {other: (0.30, 0.32)}
    market.look()
    before = market.broker.get_positions()
    monkeypatch.setattr(market.broker, "get_positions", lambda: before)
    for seconds in (0, 30, 60):
        market.look(at=DEADLINE - timedelta(hours=5) + timedelta(seconds=seconds))
    monkeypatch.undo()
    assert market.held == {} and len(market.closes) == 2


# --- one fault must not stop the rest -------------------------------------------------------


def broken_order(market, status="accepted"):
    market.store.save_order(OrderRecord(
        account_id="PA-SIM", client_order_id="other", cycle_id="c1", purpose="open", quantity=1, status=status,
        legs=[("XSP261009C00610000", "SELL", 1)], limit_price=-0.4, created_at=NOW,
        expires_at=NOW + timedelta(minutes=5), broker_order_id="gone"))


def test_an_order_that_cannot_be_looked_up_does_not_stop_the_other_closes(market, monkeypatch):
    broken_order(market)
    real = market.broker.get_order

    def get_order(order_id):
        if order_id == "gone":
            raise ConnectionError("no answer for this one")
        return real(order_id)
    monkeypatch.setattr(market.broker, "get_order", get_order)
    assert market.look(0.90, 0.50, at=DEADLINE - timedelta(hours=5)) is True
    assert market.held == {} and "no answer for this one" in market.texts


def test_an_order_the_broker_does_not_know_any_more_ends(market):
    broken_order(market)
    market.look(0.90, 0.50)
    assert market.store.orders("PA-SIM")[1].status == "not_found" and "does not know" in market.texts
    assert market.look(0.40, 0.20) is False


def test_a_close_that_fails_does_not_stop_the_next_one(market, monkeypatch):
    calls = {"XSP261009C00610000": -1, "XSP261009C00615000": 1}
    market.broker._state["held"].update(calls)
    market.quotes.update({symbol: (0.3, 0.3) for symbol in calls})
    market.store.save_order(OrderRecord(
        account_id="PA-SIM", client_order_id="open-2", cycle_id="c1", purpose="open", quantity=1, status="filled",
        legs=[("XSP261009C00610000", "SELL", 1), ("XSP261009C00615000", "BUY", 1)], limit_price=-0.4, filled_qty=1,
        filled_price=-0.4, created_at=NOW - timedelta(hours=1), expires_at=NOW, broker_order_id="b"))
    real = market.monitor._close_spread

    def close(opened, *rest):
        if opened.client_order_id == "open-1":
            raise ValueError("something is wrong with this one")
        real(opened, *rest)
    monkeypatch.setattr(market.monitor, "_close_spread", close)
    market.look(at=DEADLINE - timedelta(hours=5))
    assert market.held == {SHORT: -2, LONG: 2} and "something is wrong" in market.texts


# --- single legs ----------------------------------------------------------------------------


def only(market, **legs):
    """Leave the account with these contracts only, none of them opened by this program."""
    market.look(0.40, 0.20)
    market.broker._state["held"] = {symbol: quantity for symbol, (quantity, _) in legs.items()}
    market.quotes = {symbol: quotes for symbol, (_, quotes) in legs.items()}


def test_a_single_leg_in_a_wide_market_is_closed_with_a_rising_price(market):
    other = "XSP261009C00610000"
    only(market, **{other: (-1, (0.05, 0.15))})
    for step in range(12):
        market.look(at=DEADLINE - timedelta(hours=6) + timedelta(minutes=6 * step))
    limits = [o.limit_price for o in market.closes[1:]]
    assert market.held == {} and limits == sorted(limits) and limits[-1] >= 0.15


def test_a_cheap_long_leg_is_sold_for_one_cent_less(market):
    other = "XSP261009C00610000"
    only(market, **{other: (1, (0.03, 0.05))})  # middle 0.04; 5% less is 0.038
    market.look()
    market.look(at=DEADLINE - timedelta(hours=5))
    assert market.held == {} and market.closes[1].limit_price == pytest.approx(0.03)


def test_a_long_leg_is_kept_until_the_short_one_is_gone(market):
    short, long = "XSP261009C00610000", "XSP261009C00615000"
    only(market, **{short: (-1, (0.05, 0.15)), long: (1, (0.03, 0.05))})
    for step in range(12):
        market.look(at=DEADLINE - timedelta(hours=6) + timedelta(minutes=6 * step))
        assert short not in market.held or market.held.get(long) == 1
    assert market.held == {}


def test_a_forced_close_does_not_need_the_calendar_of_the_broker(market, monkeypatch):
    monkeypatch.setattr(market.broker, "is_market_open", lambda: None)  # no answer
    market.look(0.40, 0.20)
    assert market.held != {}  # taking profit can wait
    market.look(at=DEADLINE - timedelta(hours=5))
    assert market.held == {}


def test_without_an_answer_a_forced_close_still_waits_for_trading_hours(market, monkeypatch):
    monkeypatch.setattr(market.broker, "is_market_open", lambda: None)
    market.look(0.90, 0.50, at=DEADLINE - timedelta(hours=8))  # 08:00 in New York
    assert market.closes == [] and market.broker._state["sent"] == 1


def test_on_a_holiday_nothing_is_sent_and_the_next_day_starts_at_the_first_price(market, monkeypatch):
    monkeypatch.setattr(market.broker, "is_market_open", lambda: False)
    for minutes in (0, 6, 12):  # Thursday from 15:30 in New York
        market.look(0.90, 0.50, at=DEADLINE - timedelta(hours=24.5) + timedelta(minutes=minutes))
    assert market.closes == [] and market.broker._state["sent"] == 1
    monkeypatch.undo()
    assert market.look(at=DEADLINE - timedelta(hours=6)) is False
    assert [(o.client_order_id, o.limit_price) for o in market.closes] == [("open-1-close-1", 0.47)]  # 0.945 - 0.475


# --- the watch ends ---------------------------------------------------------------------------


OTHER = "XSP261009C00610000"


def lost_close(tmp_path, stray):
    """A closing order that was saved but never arrived, for a spread or for a leg of somebody else."""
    market = Market(tmp_path, [{"kind": "fill"}] * (1 + stray) + [{"kind": "lost_before"}])
    if stray:
        only(market, **{OTHER: (-1, (0.30, 0.32))})
        market.look()
        market.look(at=DEADLINE - timedelta(hours=5))
    else:
        market.look(0.40, 0.20)
    assert market.held != {} and market.closes[-1].status == "saved"
    return market


@pytest.mark.parametrize("stray", [False, True])
def test_a_lost_close_is_given_up_when_the_position_is_gone(tmp_path, stray):
    market = lost_close(tmp_path, stray)
    market.broker._state["held"] = {}  # closed by hand
    assert market.look() is True and market.closes[-1].status == "saved"  # the broker's list may only be late
    assert market.look() is False
    assert market.closes[-1].status == "not_sent"
    if not stray:
        assert market.store.orders("PA-SIM")[0].status == "closed_elsewhere"


@pytest.mark.parametrize("stray", [False, True])
def test_a_lost_close_is_sent_again_with_the_same_id_while_the_position_is_there(tmp_path, stray):
    market = lost_close(tmp_path, stray)
    before = [o.client_order_id for o in market.closes]
    assert market.look() is False
    assert market.held == {} and [o.client_order_id for o in market.closes] == before


@pytest.mark.parametrize("stray", [False, True])
def test_a_lost_close_is_kept_while_the_broker_does_not_say_if_it_arrived(tmp_path, monkeypatch, stray):
    market = lost_close(tmp_path, stray)
    market.broker._state["held"] = {}

    def fail(_):
        raise ConnectionError("offline")
    monkeypatch.setattr(market.broker, "find_order_by_client_order_id", fail)
    for _ in range(3):
        assert market.look() is True
    assert market.closes[-1].status == "saved"


# --- after expiry -----------------------------------------------------------------------------


MONDAY = datetime(2026, 10, 12, 15, tzinfo=timezone.utc)  # the market is open again


EXPIRED = ("The options expired on 9 October 2026 or were closed elsewhere before this program closed them; "
           "the broker has the result")


def alarms(caplog):
    return [record.getMessage() for record in caplog.records if record.levelname == "CRITICAL"]


def test_after_expiry_the_event_names_the_expiry(market, caplog):
    market.look()
    assert market.look(at=MONDAY) is True
    assert market.look() is False
    assert EXPIRED in market.texts and alarms(caplog) == [f"position: {EXPIRED}"]
    assert "outside this program" not in market.texts and market.broker._state["sent"] == 1


def test_no_order_is_sent_for_an_expired_option_that_the_broker_still_lists(market, monkeypatch, caplog):
    market.look()
    listed = market.broker.get_positions()
    monkeypatch.setattr(market.broker, "get_positions", lambda: listed)
    for minutes in (0, 6, 12):
        assert market.look(at=MONDAY + timedelta(minutes=minutes)) is True
    assert market.closes == [] and market.broker._state["sent"] == 1
    assert market.texts.count(EXPIRED) == 1 and alarms(caplog) == [f"position: {EXPIRED}"]
    monkeypatch.undo()  # now the broker takes it off its list
    assert market.look() is True and market.look() is False
    assert market.texts.count(EXPIRED) == 1 and "outside this program" not in market.texts


def test_an_expired_leg_of_somebody_else_does_not_hold_up_the_others(market, monkeypatch, caplog):
    later = "XSP261013C00615000"
    only(market, **{OTHER: (-1, (0.30, 0.32)), later: (1, (0.30, 0.32))})
    real, listed = market.broker.get_positions, [p for p in market.broker.get_positions() if p.symbol == OTHER]
    monkeypatch.setattr(market.broker, "get_positions", lambda: listed + [p for p in real() if p.symbol != OTHER])
    market.look(at=MONDAY + timedelta(hours=4))  # 15:00 in New York, 25 hours before the later one ends
    assert market.look() is True
    assert [o.parent for o in market.closes[1:]] == [f"stray-{later}"]
    text = f"The option {OTHER} expired before it was closed; the broker has the result"
    assert market.look() is True and market.texts.count(text) == 1 and alarms(caplog) == [f"position: {text}"]


# --- a forced close that cannot be sent -------------------------------------------------------


def by_hand(market):
    return [e["text"] for e in market.store.events("PA-SIM", "c1") if "by hand in Alpaca" in e["text"]]


@pytest.mark.parametrize("stray", [False, True])
@pytest.mark.parametrize(("fault", "why"), [
    ("closed", "Alpaca says that the market is closed"), ("no price", "No price for "),
])
def test_a_forced_close_that_cannot_be_sent_asks_the_owner_once_a_day(market, monkeypatch, caplog, stray, fault, why):
    market.look(0.90, 0.50)
    if stray:
        only(market, **{OTHER: (-1, (0.30, 0.32))})
        market.look()
    if fault == "closed":
        monkeypatch.setattr(market.broker, "is_market_open", lambda: False)
    else:
        market.quotes = {}
    sent = market.broker._state["sent"]
    market.look(at=DEADLINE - timedelta(hours=26))  # not due yet
    market.look(at=DEADLINE - timedelta(hours=10))  # due, but it is 06:00 in New York: nobody can trade
    assert by_hand(market) == []
    for minutes in (0, 6, 12):
        assert market.look(at=DEADLINE - timedelta(hours=5) + timedelta(minutes=minutes)) is True
    (text,) = by_hand(market)
    assert text.startswith(why) and "9 October" in text and market.broker._state["sent"] == sent
    assert [r.levelname for r in caplog.records if "by hand in Alpaca" in r.getMessage()] == ["ERROR"]


def test_an_unknown_short_leg_that_ends_later_does_not_hold_back_a_long_one(market):
    later = "XSP261013C00610000"
    only(market, **{later: (-1, (0.30, 0.32)), "XSP261009C00615000": (1, (0.30, 0.32))})
    market.look()
    market.look(at=DEADLINE - timedelta(hours=5))
    assert market.held == {later: -1}


@pytest.mark.parametrize("stray", [False, True])
@pytest.mark.parametrize("fault", ["closed", "no price"])
def test_after_a_restart_the_alarm_is_shown_again_but_saved_once(market, monkeypatch, caplog, stray, fault):
    market.look(0.90, 0.50)
    if stray:
        only(market, **{OTHER: (-1, (0.30, 0.32))})
    if fault == "closed":
        monkeypatch.setattr(market.broker, "is_market_open", lambda: False)
    else:
        market.quotes = {}
    for start in (0, 20):
        market.monitor = PositionMonitor(market.broker, market.store, clock=lambda: market.now)
        for minutes in (0, 6, 12):
            market.look(at=DEADLINE - timedelta(hours=5) + timedelta(minutes=start + minutes))
    (text,) = by_hand(market)
    assert (OTHER if stray else SHORT) in text and (stray or LONG in text)
    assert [r.levelname for r in caplog.records if r.getMessage() == f"error: {text}"] == ["ERROR"] * 2


def last_hours(tmp_path, stray, kind):
    """A position of which every closing order gets this answer."""
    market = Market(tmp_path, [{"kind": "fill"}] * (1 + stray) + [{"kind": kind}] * 20)
    if stray:
        only(market, **{OTHER: (-1, (0.30, 0.32))})
        market.look()
    else:
        market.look(0.90, 0.50)
    return market


@pytest.mark.parametrize("stray", [False, True])
def test_a_forced_close_that_is_not_filled_in_the_last_hour_asks_the_owner(tmp_path, caplog, stray):
    market = last_hours(tmp_path, stray, "no_fill")
    market.look(at=DEADLINE - timedelta(minutes=80))
    market.look(at=DEADLINE - timedelta(minutes=70))
    assert by_hand(market) == []
    for minutes in (55, 54, 48, 42):  # at 54 the order of 55 is still working
        assert market.look(at=DEADLINE - timedelta(minutes=minutes)) is True
    (text,) = by_hand(market)
    assert "not filled" in text and (OTHER if stray else SHORT) in text and "9 October" in text
    assert [r.levelname for r in caplog.records if r.getMessage() == f"error: {text}"] == ["ERROR"]


@pytest.mark.parametrize("stray", [False, True])
def test_a_forced_close_that_is_filled_in_the_last_hour_raises_no_alarm(tmp_path, monkeypatch, stray):
    market = last_hours(tmp_path, stray, "fill")
    listed = market.broker.get_positions()
    monkeypatch.setattr(market.broker, "get_positions", lambda: listed)  # the list is behind the orders
    market.look(at=DEADLINE - timedelta(minutes=55))
    market.look(at=DEADLINE - timedelta(minutes=54))
    monkeypatch.undo()
    assert market.look() is False and market.held == {} and by_hand(market) == []


def test_a_position_closed_by_hand_in_the_last_hour_raises_no_alarm(tmp_path):
    market = last_hours(tmp_path, False, "no_fill")
    market.look(at=DEADLINE - timedelta(minutes=65))
    market.broker._state["held"] = {}
    market.look(at=DEADLINE - timedelta(minutes=55))
    assert by_hand(market) == []


# --- a trade that was changed outside this program ----------------------------------------------


def bought_leg_gone(tmp_path, script=()):
    """The bought leg was closed by hand; the sold one is left without protection, three days before expiry."""
    market = Market(tmp_path, script)
    market.look()
    del market.broker._state["held"][LONG]
    return market


def left_over(caplog):
    return [r.levelname for r in caplog.records if "may have lost its protection" in r.getMessage()]


def test_a_sold_leg_left_over_from_a_changed_trade_is_bought_back_at_once(tmp_path, caplog):
    market = bought_leg_gone(tmp_path)
    assert market.look() is True and market.closes == []  # the broker's list may only be late
    assert market.look() is False
    (close,) = market.closes
    assert market.held == {} and close.legs == [(SHORT, "BUY", 1)] and close.quantity == 2
    assert close.limit_price == pytest.approx(1.01 * 1.05) and close.cycle_id == "c1"
    assert left_over(caplog) == ["ERROR"] and SHORT in market.texts
    assert "Not opened by this program" not in market.texts


def test_a_list_without_the_bought_leg_for_a_moment_changes_nothing(tmp_path, monkeypatch, caplog):
    market = Market(tmp_path)
    market.look()
    real = market.broker.get_positions
    monkeypatch.setattr(market.broker, "get_positions", lambda: [p for p in real() if p.symbol != LONG])
    for minutes in (1, 2, 5):
        market.look(at=NOW + timedelta(minutes=6 + minutes))
    monkeypatch.undo()
    market.look()
    assert market.closes == [] and market.held == {SHORT: -2, LONG: 2} and left_over(caplog) == []


def test_a_list_that_changes_again_starts_the_wait_again(tmp_path):
    market = bought_leg_gone(tmp_path)
    market.look()
    market.broker._state["held"][SHORT] = -1  # one of the two was bought back by hand as well
    market.look()
    assert market.closes == []
    market.look()
    assert [o.quantity for o in market.closes] == [1] and market.held == {}


def test_after_a_restart_the_sold_leg_is_bought_back_once(tmp_path, monkeypatch, caplog):
    market = bought_leg_gone(tmp_path)
    monkeypatch.setattr(market.broker, "is_market_open", lambda: False)
    market.look()
    market.look()
    assert market.store.orders("PA-SIM")[0].status == "closed_elsewhere" and market.closes == []
    monkeypatch.undo()
    market.monitor = PositionMonitor(market.broker, market.store, clock=lambda: market.now)
    assert market.look() is True and market.closes == []  # the new process has to see it for five minutes too
    assert market.look() is False
    assert market.held == {} and len(market.closes) == 1 and left_over(caplog) == ["ERROR", "ERROR"]


@pytest.mark.parametrize("lost", ["lost_before", "lost_after"])
def test_a_lost_buy_back_is_never_sent_twice(tmp_path, monkeypatch, lost):
    market = bought_leg_gone(tmp_path, [{"kind": "fill"}, {"kind": lost}])
    market.look()
    before = market.broker.get_positions()
    monkeypatch.setattr(market.broker, "get_positions", lambda: before)  # the list stays behind the orders
    market.look()
    market.look(at=market.now + timedelta(seconds=30))
    market.look(at=market.now + timedelta(seconds=30))
    monkeypatch.undo()
    market.look()
    assert market.held == {} and [o.client_order_id for o in market.closes] == [f"stray-{SHORT}-close-1"]


def test_a_buy_back_that_is_not_filled_is_tried_again_at_a_higher_price(tmp_path):
    market = bought_leg_gone(tmp_path, [{"kind": "fill"}, {"kind": "no_fill"}])
    for _ in range(3):
        market.look()
    assert market.held == {} and [o.status for o in market.closes] == ["canceled", "filled"]
    assert market.closes[1].limit_price > market.closes[0].limit_price


def test_without_a_price_the_sold_leg_is_not_bought_back_and_the_owner_is_asked(tmp_path, caplog):
    market = bought_leg_gone(tmp_path)
    market.quotes = {}
    for _ in range(3):
        assert market.look() is True
    (text,) = by_hand(market)
    assert market.closes == [] and text.startswith(f"No price for {SHORT}") and "6 October" in text
    market.quotes = {SHORT: (3.00, 3.02)}
    assert market.look() is False and market.held == {}


def test_at_night_the_sold_leg_waits_for_the_session(tmp_path):
    market = bought_leg_gone(tmp_path)
    night = NOW + timedelta(hours=8)  # 18:30 in New York
    market.look(at=night)
    market.look(at=night + timedelta(minutes=6))
    assert market.closes == [] and by_hand(market) == []
    market.look(at=NOW + timedelta(days=1))
    assert market.held == {} and len(market.closes) == 1


def test_a_bought_leg_that_is_left_over_is_left_alone(market, caplog):
    market.look()
    del market.broker._state["held"][SHORT]
    for _ in range(4):
        assert market.look() is True
    assert market.closes == [] and market.held == {LONG: 2} and left_over(caplog) == []
