"""An opening order is saved before it is sent, and a restart finds it again."""

from datetime import datetime, timedelta, timezone

import pytest

from agents.risk_manager import LegIntent, OrderIntent, RiskDecision, RiskStatus
from evaluation.store import SqliteCyclePersistence
from execution.force_close_guard import ForceCloseGuard, ShortLegPosition
from execution.order_dispatcher import OrderDispatcher, _spread_aggregate_limit
from execution.sim_broker import SimBroker, SimEvent
from tests.test_sim_broker import LONG, QUOTES, SHORT

NOW = datetime(2026, 10, 6, 14, 30, tzinfo=timezone.utc)


def decision(sell=0.951, buy=0.543):
    day = datetime(2026, 10, 9, tzinfo=timezone.utc)
    return RiskDecision(
        decision=RiskStatus.APPROVED, proposal_id="p",
        order_intent=OrderIntent(
            intent_id="i", proposal_id="p", account_id="PA-SIM", tp_credit_threshold=1, sl_credit_threshold=1,
            legs=[LegIntent(symbol=SHORT, action="SELL", quantity=1, limit_price=sell, expiration=day),
                  LegIntent(symbol=LONG, action="BUY", quantity=1, limit_price=buy, expiration=day)],
            expires_at=NOW + timedelta(minutes=5), idempotency_key="open-1"))


@pytest.fixture
def store(tmp_path):
    return SqliteCyclePersistence(tmp_path / "a.db")


def sim(*kinds):
    return SimBroker([SimEvent(kind=kind) for kind in kinds], quotes=lambda: QUOTES, clock=lambda: NOW)


def send(broker, store, now=NOW):
    return OrderDispatcher(broker, clock=lambda: now, store=store, cycle_id="c1").dispatch(decision())


def test_the_order_is_saved_before_the_broker_sees_it(store):
    broker, seen = sim(), []
    submit = broker.submit_order

    def watching(**kwargs):
        seen.extend(store.orders("PA-SIM"))
        return submit(**kwargs)

    broker.submit_order = watching
    send(broker, store)
    assert [(o.client_order_id, o.status, o.broker_order_id) for o in seen] == [("open-1", "saved", None)]
    assert store.orders("PA-SIM")[0].broker_order_id == "sim-1"


def test_a_lost_answer_is_looked_up_at_once(store):
    broker = sim("lost_after")
    result = send(broker, store)
    assert (result.broker_order_id, result.error) == ("sim-1", None)
    assert store.orders("PA-SIM")[0].broker_order_id == "sim-1"


def test_a_late_restart_still_finds_the_order_that_was_accepted(store):
    broker = sim()
    send(broker, None)  # accepted, then the program stopped before it could save
    result = send(broker, store, now=NOW + timedelta(hours=2))
    assert result.idempotent_skip and store.orders("PA-SIM")[0].broker_order_id == "sim-1"


def test_a_late_restart_does_not_send_an_expired_order(store):
    broker = sim()
    result = send(broker, store, now=NOW + timedelta(minutes=5))
    assert "expired" in result.rejected_reason
    assert broker.find_order_by_client_order_id("open-1") is None and store.orders("PA-SIM") == []


def test_the_limit_has_two_decimals_and_is_never_worse_than_approved():
    assert _spread_aggregate_limit(decision().order_intent) == -0.41  # 0.543 - 0.951 = -0.408
    assert _spread_aggregate_limit(decision(sell=0.10, buy=0.543).order_intent) == 0.44  # pays 0.443 at most


class TestForcedClose:
    def leg(self, **changes):
        fields = {"leg_id": SHORT, "symbol": SHORT, "position_type": "put", "strike": 585.0, "quantity": -1,
                  "expiration": NOW + timedelta(hours=5), "mark_price": 1.00}
        return ShortLegPosition(**(fields | changes))

    def test_no_price_means_no_order_and_a_new_try_later(self):
        guard = ForceCloseGuard()
        assert guard.assess([self.leg(mark_price=None)], NOW) == []
        assert len(guard.assess([self.leg()], NOW)) == 1

    def test_a_sale_asks_less_than_the_mark(self):
        assert ForceCloseGuard().assess([self.leg(quantity=1)], NOW)[0].limit_price == pytest.approx(0.95)

    def test_a_restart_uses_the_same_order_id(self):
        first = ForceCloseGuard().assess([self.leg()], NOW)[0]
        second = ForceCloseGuard().assess([self.leg()], NOW + timedelta(minutes=3))[0]
        assert first.idempotency_key == second.idempotency_key
