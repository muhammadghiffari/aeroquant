"""Worked examples for closing a short-premium position, done by hand.

Sold for 1.00 per share. Profit = 1.00 - the cost to buy it back.
Take profit at half of the credit. Stop at a loss of 1.25 times the credit.
"""

import math

import pytest

from orchestrator.boundaries import DefaultExitPolicy


@pytest.mark.parametrize(("cost_now", "expected"), [
    (0.40, (True, "take_profit")),   # profit 0.60, more than 0.50
    (0.50, (True, "take_profit")),   # exactly half
    (0.60, (False, "hold")),         # profit 0.40
    (1.50, (False, "hold")),         # loss 0.50
    (2.25, (True, "stop_loss")),     # exactly 1.25
    (2.30, (True, "stop_loss")),     # loss 1.30
])
def test_sold_for_one_dollar(cost_now, expected):
    assert DefaultExitPolicy().should_close(entry_credit=1.00, cost_to_close=cost_now) == expected


@pytest.mark.parametrize("bad", [math.nan, math.inf])
def test_a_missing_price_never_closes_and_never_guesses(bad):
    with pytest.raises(ValueError):
        DefaultExitPolicy().should_close(entry_credit=1.00, cost_to_close=bad)
