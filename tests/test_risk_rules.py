"""Risk rules checked against sums done by hand."""

import math
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from agents.risk_manager import LegSpec, RiskManager, RiskParams, RiskStatus, SpreadSpec, TradeProposal
from data_engine.market_time import NEW_YORK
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


def shown(decision, name):
    return next(check.value for check in decision.checks if check.name == name)


class TestWorstCredit:
    @pytest.mark.parametrize(("short", "long", "worst"), [
        # Middle price: 2 x (1.02 - 0.98) = 0.08 income. Worst: 2 x (1.00 x 0.95 - 1.00 x 1.05) = -0.20
        ((1.00, 1.04), (0.96, 1.00), "pay $0.2000 per share before rounding to a cent"),
        # Middle price: 2 x (2.10 - 1.90) = 0.40 income. Worst: 2 x (2.10 x 0.95 - 1.90 x 1.05) = 0
        ((2.10, 2.10), (1.90, 1.90), "pay $0.0000 per share before rounding to a cent"),
    ])
    def test_a_condor_that_could_bring_in_nothing_is_refused(self, short, long, worst):
        proposal = make_iron_condor_proposal()
        for leg_ in proposal.spread.legs:
            leg_.bid_price, leg_.ask_price = short if leg_.is_short else long
            leg_.mid_price = (leg_.bid_price + leg_.ask_price) / 2
        decision = RiskManager().evaluate(proposal)
        assert decision.rule_names == ["NO_CREDIT_AT_WORST_PRICE"]
        assert shown(decision, "Income at the worst price") == worst

    @pytest.mark.parametrize("quantity", [1, 2])
    def test_a_normal_condor_shows_its_income_for_one_share(self, quantity):
        # 2 x 2.00 x 0.95 - 2 x 0.0536 = 3.6928; the order rounds each leg to four decimals
        proposal = make_iron_condor_proposal()
        for leg_ in proposal.spread.legs:
            leg_.quantity = quantity
        decision = RiskManager().evaluate(proposal)
        assert decision.decision == RiskStatus.APPROVED
        assert shown(decision, "Income at the worst price") == "receive $3.6928 per share before rounding to a cent"

    def test_an_endless_price_is_not_an_income(self):
        proposal = make_iron_condor_proposal()
        short_call = proposal.spread.legs[2]
        short_call.bid_price = short_call.ask_price = short_call.mid_price = math.inf
        assert "NO_CREDIT_AT_WORST_PRICE" in RiskManager().evaluate(proposal).rule_names


class TestExposure:
    @pytest.mark.parametrize("claimed", [0.0, 0.00609])
    def test_the_loss_at_the_worst_price_counts(self, claimed):
        # 59.38% now. The middle price adds 0.609% and would fit; the worst price adds 0.631%: 60.01%.
        proposal = make_iron_condor_proposal(current_exposure_pct=0.5938, new_trade_exposure_pct=claimed)
        decision = RiskManager().evaluate(proposal)
        assert decision.rule_names == ["MAX_EXPOSURE_EXCEEDED"]
        assert "this trade 0.63%" in decision.reasons[0]

    def test_a_higher_figure_in_the_proposal_still_counts(self):
        proposal = make_iron_condor_proposal(current_exposure_pct=0.55, new_trade_exposure_pct=0.06)
        assert RiskManager().evaluate(proposal).rule_names == ["MAX_EXPOSURE_EXCEEDED"]


class TestFiguresOfTheProposal:
    def test_a_made_up_middle_price_does_not_hide_a_wide_quote(self):
        proposal = make_iron_condor_proposal()
        short_put = proposal.spread.legs[0]
        short_put.ask_price, short_put.mid_price = 2.40, 100.0
        assert RiskManager().evaluate(proposal).rule_names == ["LIQUIDITY_INSUFFICIENT"]

    def test_quotes_from_the_future_are_refused(self):
        proposal = make_iron_condor_proposal()
        proposal.timestamp += timedelta(hours=1)
        assert RiskManager().evaluate(proposal).rule_names == ["OLD_DATA"]


class TestWrongNumbers:
    @pytest.mark.parametrize(("part", "field"), [
        ("leg", "strike"), ("leg", "bid_price"), ("leg", "ask_price"), ("leg", "mid_price"),
        ("spread", "net_credit"), ("spread", "max_credit"), ("spread", "max_loss"),
        ("proposal", "account_buying_power"), ("proposal", "account_equity"), ("proposal", "daily_realized_pnl_pct"),
    ])
    def test_an_endless_number_is_refused_by_the_models(self, part, field):
        proposal = make_iron_condor_proposal()
        model, data = {
            "leg": (LegSpec, proposal.spread.legs[3]), "spread": (SpreadSpec, proposal.spread),
            "proposal": (TradeProposal, proposal),
        }[part]
        with pytest.raises(ValidationError, match="finite"):
            model.model_validate(data.model_dump() | {field: math.inf})

    def test_an_endless_quote_on_the_last_leg_is_a_wide_quote(self):
        proposal = make_iron_condor_proposal()
        last = proposal.spread.legs[3]
        last.ask_price = last.mid_price = math.inf
        assert "LIQUIDITY_INSUFFICIENT" in RiskManager().evaluate(proposal).rule_names

    @pytest.mark.parametrize("bid", [5.06, 5.30])
    def test_a_credit_as_large_as_the_wing_is_wrong_data(self, bid):
        # The wings are 10 wide. The two short legs bring in 10.12 or 10.60, the long ones cost 0.10.
        proposal = make_iron_condor_proposal()
        for leg_ in proposal.spread.short_legs:
            leg_.bid_price = leg_.ask_price = leg_.mid_price = bid
        decision = RiskManager().evaluate(proposal)
        assert decision.rule_names == ["INVALID_PRICE"]
        assert "wrong" in decision.reasons[0]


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
        assert len(decision.checks) == 11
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
        proposal = make_iron_condor_proposal(now=self.NOW)
        proposal.timestamp -= timedelta(minutes=6)
        decision = RiskManager(clock=lambda: self.NOW).evaluate(proposal)
        assert decision.rule_names == ["OLD_DATA"]

    def test_the_intent_expires_five_minutes_after_the_decision(self):
        proposal = make_iron_condor_proposal(now=self.NOW)
        intent = RiskManager(params=RiskParams(), clock=lambda: self.NOW).evaluate(proposal).order_intent
        assert intent.expires_at == self.NOW + timedelta(minutes=5)

    def test_the_deadline_is_the_last_trading_moment_of_the_expiry_day(self):
        now = datetime(2026, 11, 3, 15, tzinfo=timezone.utc)
        proposal = make_iron_condor_proposal(now=now)  # the legs end on 6 November
        intent = RiskManager(clock=lambda: now).evaluate(proposal).order_intent
        assert intent.force_close_deadline == datetime(2026, 11, 6, 21, tzinfo=timezone.utc)  # 16:00 in New York


def day(month, number):
    return datetime(2026, month, number, tzinfo=timezone.utc)


class TestDaysToExpiry:
    """The proposal always says 3 days. Only the legs and the clock count."""

    NOON = datetime(2026, 10, 6, 16, tzinfo=timezone.utc)
    EVENING = datetime(2026, 10, 7, 1, 30, tzinfo=timezone.utc)  # still 6 October in New York

    def decide(self, now, put_expiry, call_expiry=None):
        proposal = make_iron_condor_proposal(dte=3, now=now)
        for leg_ in proposal.spread.legs:
            leg_.expiration = put_expiry if leg_.option_type == "put" else call_expiry or put_expiry
        return RiskManager(clock=lambda: now).evaluate(proposal)

    @pytest.mark.parametrize(("now", "expiry", "rule"), [
        (NOON, day(10, 6), "DTE_ZERO_FORBIDDEN"),
        (NOON, datetime(2026, 10, 6, 22, tzinfo=NEW_YORK), "DTE_ZERO_FORBIDDEN"),  # 7 October in UTC only
        (NOON, day(10, 5), "DTE_TOO_SHORT"),
        (NOON, day(11, 15), "DTE_TOO_LONG"),
        (EVENING, day(10, 12), "DTE_TOO_LONG"),  # 5 days in UTC, 6 in New York
    ])
    def test_legs_outside_the_range_are_refused(self, now, expiry, rule):
        assert self.decide(now, expiry).rule_names == [rule]

    @pytest.mark.parametrize(("now", "expiry", "days"), [
        (EVENING, day(10, 7), "1"),  # 0 days in UTC
        (datetime(2026, 11, 25, 16, tzinfo=timezone.utc), day(11, 27), "2"),  # over a market holiday
    ])
    def test_days_are_calendar_days_in_new_york(self, now, expiry, days):
        decision = self.decide(now, expiry)
        assert decision.decision == RiskStatus.APPROVED
        assert shown(decision, "Days to expiry") == days

    @pytest.mark.parametrize(("call_expiry", "rule", "days"), [
        (day(10, 6), "DTE_ZERO_FORBIDDEN", "0 to 3"),
        (day(11, 15), "DTE_TOO_LONG", "3 to 40"),
        (day(10, 11), "DEFINED_RISK_SPREAD", "3 to 5"),  # both in the range, but the loss is worked out for one day
    ])
    def test_legs_with_different_expiries_are_refused(self, call_expiry, rule, days):
        decision = self.decide(self.NOON, day(10, 9), call_expiry)
        assert decision.rule_names == [rule]
        assert shown(decision, "Days to expiry") == days
