"""Risk rules checked against sums done by hand."""

import math
from datetime import datetime, timedelta, timezone

import pytest

from agents.risk_manager import RiskManager, RiskParams, RiskStatus, SpreadSpec
from tests.conftest import make_iron_condor_proposal, make_leg


def leg(action, kind, strike, mid, quantity=1):
    return make_leg(symbol=f"{kind}{strike}", action=action, option_type=kind, strike=strike,
                    quantity=quantity, bid=mid, ask=mid)


def loss(*legs):
    spread = SpreadSpec(legs=list(legs), dte=3, net_credit=1, max_credit=1, max_loss=1)
    return RiskManager()._compute_max_loss_from_legs(spread)


def condor(quantity=1, call_wing=615.0):
    return (
        leg("SELL", "put", 555.0, 2.00, quantity), leg("BUY", "put", 545.0, 0.50, quantity),
        leg("SELL", "call", 605.0, 1.80, quantity), leg("BUY", "call", call_wing, 0.30, quantity),
    )


class TestMaxLoss:
    def test_iron_condor(self):
        # Credit 2.00 - 0.50 + 1.80 - 0.30 = 3.00. Only one side can lose: (10 - 3.00) x 100
        assert loss(*condor()) == pytest.approx(700.00)

    def test_uses_the_widest_side_and_the_number_of_contracts(self):
        # Call side is 20 wide: (20 - 3.00) x 100 x 4
        assert loss(*condor(quantity=4, call_wing=625.0)) == pytest.approx(6_800.00)

    def test_put_spread(self):
        # (10 - 1.50) x 100
        assert loss(leg("SELL", "put", 555.0, 2.00), leg("BUY", "put", 545.0, 0.50)) == pytest.approx(850.00)

    def test_a_short_call_without_a_long_call_has_no_limit(self):
        assert loss(leg("SELL", "call", 605.0, 2.00), leg("BUY", "put", 545.0, 0.50)) == math.inf

    def test_a_short_put_without_a_long_put_can_fall_to_zero(self):
        # (555 - (2.00 - 0.50)) x 100
        assert loss(leg("SELL", "put", 555.0, 2.00), leg("BUY", "call", 605.0, 0.50)) == pytest.approx(55_350.00)

    def test_the_limit_is_checked_at_the_worst_price_the_order_accepts(self):
        # At mid the loss is 609.10. The order accepts bid - 5% and ask + 5%:
        # credit 2 x 1.90 - 2 x 0.05355 = 3.6929, so the loss can be 630.71.
        proposal = make_iron_condor_proposal(account_buying_power=31_000)  # limit 620.00
        decision = RiskManager().evaluate(proposal)
        assert decision.rule_names == ["MAX_LOSS_EXCEEDED"]
        assert "630.71" in decision.reasons[0]


class TestUncoveredShorts:
    @pytest.mark.parametrize("legs", [
        (leg("SELL", "put", 555.0, 2.00), leg("BUY", "call", 605.0, 0.50)),
        (leg("SELL", "call", 605.0, 2.00), leg("BUY", "put", 545.0, 0.50)),
        (leg("SELL", "put", 555.0, 2.00, 2), leg("BUY", "put", 545.0, 0.50, 1)),
    ])
    def test_every_short_leg_needs_a_long_leg_of_its_own_kind(self, legs):
        proposal = make_iron_condor_proposal(account_buying_power=100_000_000)
        proposal.spread.legs = list(legs)
        decision = RiskManager().evaluate(proposal)
        assert decision.decision == RiskStatus.REJECTED
        assert "DEFINED_RISK_SPREAD" in decision.rule_names

    def test_the_long_leg_must_expire_on_the_same_day(self):
        proposal = make_iron_condor_proposal()
        late = proposal.spread.legs[1]
        late.expiration -= timedelta(days=1)
        assert "DEFINED_RISK_SPREAD" in RiskManager().evaluate(proposal).rule_names


class TestRecordedChecks:
    def test_an_approval_lists_every_check_with_its_value_and_limit(self):
        decision = RiskManager().evaluate(make_iron_condor_proposal())
        assert decision.decision == RiskStatus.APPROVED
        assert len(decision.checks) == 10
        assert all(check.passed and check.value and check.limit for check in decision.checks)
        by_name = {check.name: check for check in decision.checks}
        assert (by_name["Maximum loss"].value, by_name["Maximum loss"].limit) == ("$630.71", "at most $2,000.00")

    def test_a_rejection_marks_only_the_checks_that_failed(self):
        decision = RiskManager().evaluate(make_iron_condor_proposal(daily_pnl_pct=-0.035))
        assert [check.name for check in decision.checks if not check.passed] == ["Result today"]
        assert decision.rule_names == ["DAILY_PNL_HALT"]
        assert "-3.50%" in decision.reasons[0] and "-3.00%" in decision.reasons[0]


class TestClock:
    NOW = datetime(2026, 10, 6, 14, 30, tzinfo=timezone.utc)

    def test_quotes_that_got_old_during_the_debate_are_refused(self):
        proposal = make_iron_condor_proposal()
        proposal.timestamp = self.NOW - timedelta(minutes=6)
        decision = RiskManager(clock=lambda: self.NOW).evaluate(proposal)
        assert decision.rule_names == ["OLD_DATA"]

    def test_the_intent_expires_five_minutes_after_the_decision(self):
        proposal = make_iron_condor_proposal()
        proposal.timestamp = self.NOW
        intent = RiskManager(params=RiskParams(), clock=lambda: self.NOW).evaluate(proposal).order_intent
        assert intent.expires_at == self.NOW + timedelta(minutes=5)

    def test_the_deadline_is_the_last_trading_moment_of_the_expiry_day(self):
        proposal = make_iron_condor_proposal()
        for leg_ in proposal.spread.legs:
            leg_.expiration = datetime(2026, 11, 6, tzinfo=timezone.utc)
        intent = RiskManager().evaluate(proposal).order_intent
        assert intent.force_close_deadline == datetime(2026, 11, 6, 21, tzinfo=timezone.utc)  # 16:00 in New York
