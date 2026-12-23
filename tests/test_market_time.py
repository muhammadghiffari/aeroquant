from datetime import date, datetime, timezone

import pytest

from data_engine.market_time import in_session, last_trading_moment, market_date
from data_engine.options_pricing import nearest_valid_expiry


def utc(*parts):
    return datetime(*parts, tzinfo=timezone.utc)


def test_the_last_trading_moment_is_four_in_the_afternoon_in_new_york():
    assert last_trading_moment(date(2026, 10, 9)) == utc(2026, 10, 9, 20)  # summer time
    assert last_trading_moment(date(2026, 11, 6)) == utc(2026, 11, 6, 21)  # winter time


@pytest.mark.parametrize(("now", "expiry", "days"), [
    (utc(2026, 3, 6, 15), "2026-03-09", 3),       # over the change on Sunday 8 March
    (utc(2026, 10, 30, 14), "2026-11-02", 3),     # over the change on Sunday 1 November
    (utc(2026, 3, 7, 0, 30), "2026-03-09", 3),    # Friday 19:30 in New York is Saturday in UTC
    (utc(2026, 10, 31, 0, 30), "2026-11-02", 3),  # Friday 20:30 in New York
])
def test_days_to_expiry_count_new_york_days(now, expiry, days):
    found = nearest_valid_expiry([expiry], min_dte=days, max_dte=days, preferred_dte=days, as_of=now)
    assert found == expiry
    assert (date.fromisoformat(expiry) - market_date(now)).days == days


@pytest.mark.parametrize(("now", "is_open"), [
    (utc(2026, 10, 6, 13, 29), False), (utc(2026, 10, 6, 13, 30), True), (utc(2026, 10, 6, 20), False),
    (utc(2026, 11, 3, 14, 29), False), (utc(2026, 11, 3, 14, 30), True), (utc(2026, 10, 10, 15), False),
])
def test_the_session_follows_new_york_time(now, is_open):
    assert in_session(now) is is_open
