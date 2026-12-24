"""New York market time. Everything is stored in UTC; only these rules use local time."""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

NEW_YORK = ZoneInfo("America/New_York")

# A position is closed from this long before its last trading moment: 15:00 the day before.
FORCE_CLOSE_BEFORE = timedelta(hours=25)


def market_date(moment: datetime) -> date:
    """The calendar day in New York. In the evening it is already tomorrow in UTC."""
    return moment.astimezone(NEW_YORK).date()


def last_trading_moment(expiry: date) -> datetime:
    """XSP options stop trading at 16:00 New York time on their expiry day."""
    return datetime.combine(expiry, time(16), NEW_YORK).astimezone(timezone.utc)


def in_session(moment: datetime) -> bool:
    """Monday to Friday, 9:30 to 16:00. Holidays are not known here; the broker knows them."""
    local = moment.astimezone(NEW_YORK)
    return local.weekday() < 5 and time(9, 30) <= local.time() < time(16)
