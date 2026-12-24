"""
Make the replay days in fixtures/days from sums, not from a market.

    python tools/make_day.py [folder]

Prices come from the Black-Scholes functions in this repo, with a volatility skew and a
bid-ask spread added. The output is the same every time, and says "generated": true.
"""

import json
import math
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from data_engine.market_time import last_trading_moment  # noqa: E402
from data_engine.options_pricing import bs_call_delta, bs_call_price, bs_put_delta, bs_put_price  # noqa: E402

START = datetime(2026, 10, 6, 14, 30, tzinfo=timezone.utc)  # a Tuesday, 10:30 in New York
SPOT = 600.0
YEAR = 260


def symbol(expiry: date, kind: str, strike: float) -> str:
    return f"XSP{expiry:%y%m%d}{'P' if kind == 'put' else 'C'}{round(strike * 1000):08d}"


def quotes(spot: float, iv: float, expiry: date, now: datetime, half_spread: float) -> dict[str, dict]:
    """Out-of-the-money contracts within 8% of the starting price."""
    days = (last_trading_moment(expiry) - now) / timedelta(days=1)
    found = {}
    for strike in range(round(SPOT * 0.92), round(SPOT * 1.08) + 1):
        kind = "put" if strike < SPOT else "call"
        # Skew: puts below the market cost more volatility than calls above it.
        strike_iv = iv * (1 + (1.5 if kind == "put" else 0.3) * abs(SPOT - strike) / SPOT)
        price = (bs_put_price if kind == "put" else bs_call_price)(spot, strike, strike_iv, days)
        delta = (bs_put_delta if kind == "put" else bs_call_delta)(spot, strike, strike_iv, days)
        bid = round(price * (1 - half_spread), 2)
        ask = max(round(price * (1 + half_spread), 2), round(bid + 0.01, 2))
        found[symbol(expiry, kind, strike)] = {"bid": bid, "ask": ask, "delta": round(delta, 4)}
    return found


def history(until: date, iv_now: float) -> tuple[dict, dict]:
    """A year of closes and volatility: slow waves, ending at today's values."""
    days = [until]
    while len(days) < YEAR:
        day = days[-1] - timedelta(days=1)
        while day.weekday() > 4:
            day -= timedelta(days=1)
        days.append(day)
    closes, ivs = {}, {}
    for age, day in reversed(list(enumerate(days))):
        closes[day.isoformat()] = round(SPOT - 0.15 * age + 6 * math.sin(age / 7) + 2 * math.sin(age / 1.7), 2)
        ivs[day.isoformat()] = round(0.18 + 0.06 * math.sin(age / 20), 4)
    ivs[until.isoformat()] = iv_now
    return closes, ivs


def make_day(
    title: str, *, start: datetime = START, days_to_expiry: int = 3, iv: float = 0.23, half_spread: float = 0.01,
    quote_age_minutes: int = 0, daily_pnl: float = 0.0, news: tuple[str, ...] = ("No major events are planned.",),
    later: tuple[tuple[datetime, float, float], ...] = (),
) -> dict:
    expiry = start.date() + timedelta(days=days_to_expiry)
    quoted_at = start - timedelta(minutes=quote_age_minutes)
    closes, ivs = history(start.date(), iv)
    return {
        "generated": True,
        "title": title,
        "as_of": start.isoformat(),
        "symbol": "XSP",
        "spot": SPOT,
        "iv_atm": iv,
        "closes": closes,
        "iv_history": ivs,
        "chain": {
            "as_of": quoted_at.isoformat(),
            "snapshot_id": f"generated-{quoted_at:%Y%m%d-%H%M}",
            "data_tier": "generated",
            "quotes": [
                {"symbol": name, **quote}
                for name, quote in quotes(SPOT, iv, expiry, quoted_at, half_spread).items()
            ],
        },
        "account": {
            "buying_power": 100_000.0, "equity": 100_000.0, "current_exposure_pct": 0.0,
            "daily_realized_pnl_pct": daily_pnl, "week_realized_pnl_pct": daily_pnl,
            "open_positions": 0, "consecutive_rejections": 0,
        },
        "news": list(news),
        "broker": [],
        "later": [
            {
                "as_of": moment.isoformat(), "spot": spot,
                "quotes": {
                    name: [quote["bid"], quote["ask"]]
                    for name, quote in quotes(spot, iv_then, expiry, moment, half_spread).items()
                },
            }
            for moment, spot, iv_then in later
        ],
    }


HOUR, DAY = timedelta(hours=1), timedelta(days=1)
THURSDAY = START + 2 * DAY

DAYS = {
    "approved": make_day(
        "A calm market: the trade is approved and closed with a profit",
        later=((START + 3 * HOUR, 600.5, 0.23), (START + DAY, 601.0, 0.21), (START + DAY + 5 * HOUR, 600.0, 0.18)),
    ),
    "stop-loss": make_day(
        "The market falls: the trade is approved and closed with a loss",
        later=((START + 3 * HOUR, 597.0, 0.25), (START + DAY, 583.0, 0.34)),
    ),
    "close-to-expiry": make_day(
        "One day to expiry: the position is closed before it can expire", start=THURSDAY, days_to_expiry=1, iv=0.34,
        later=((THURSDAY + 3 * HOUR, 599.0, 0.34), (THURSDAY + 5 * HOUR, 599.0, 0.35)),
    ),
    "low-volatility": make_day("Options are cheap: no trade", iv=0.14),
    "wide-spread": make_day("Bid and ask are far apart: no trade", half_spread=0.08),
    "old-data": make_day("The quotes are 20 minutes old: no trade", quote_age_minutes=20),
    "loss-limit": make_day("Today's loss limit is reached: no trade", daily_pnl=-0.035),
}


def main(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, day in DAYS.items():
        text = json.dumps(day, indent=1).replace("\n    ", " ").replace("\n   }", " }")
        (folder / f"{name}.json").write_text(text + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "fixtures" / "days")
