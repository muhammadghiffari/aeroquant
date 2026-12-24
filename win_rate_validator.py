"""
How often did the price stay between the short strikes until expiry?

    python win_rate_validator.py prices.csv

The CSV has the columns date, close and vix, one row for each trading day: closes of the
S&P 500 and of the VIX, which is the volatility in percent. Nothing is downloaded.

This is a rough check, not a test of the strategy. It uses VIX in place of real option
prices, holds every trade to expiry, and leaves out the stop, the early close and all costs.
"""

import argparse
import sys

import numpy as np
import pandas as pd


def load_data(path) -> tuple[pd.Series, pd.Series]:
    """Closes and volatility (0.18 = 18%), by date. A file with a hole or a strange value is refused."""
    table = pd.read_csv(path)
    if not {"date", "close", "vix"} <= set(table.columns):
        raise ValueError("the CSV needs the columns date, close, vix")
    if table[["date", "close", "vix"]].isna().any().any():
        raise ValueError("the CSV has an empty cell")
    table = table.assign(date=pd.to_datetime(table["date"])).set_index("date").sort_index()
    if table.index.has_duplicates:
        raise ValueError("a date comes twice in the CSV")
    numbers = table[["close", "vix"]].astype(float)
    if not (np.isfinite(numbers) & (numbers > 0)).all().all():
        raise ValueError("every close and vix must be a number above zero")
    return numbers["close"], numbers["vix"] / 100


def expected_move_pct(iv_annualized: float, dte: int) -> float:
    """The usual size of a move in this many calendar days, as a part of the price."""
    return iv_annualized * np.sqrt(dte / 365.0)


def backtest_win_rate(underlying: pd.Series, iv: pd.Series, dte: int, short_strike_em_mult: float) -> dict:
    """
    One trade from each day: short strikes at this many expected moves from the price.
    It wins if the close on the expiry day is between them.

    ``dte`` counts calendar days, like the expected move. If the day it leads to is not a
    trading day, no option expires then and there is no trade.
    """
    wins = total = 0
    for day, spot in underlying.items():
        expiry = day + pd.Timedelta(days=dte)
        if expiry not in underlying.index:
            continue
        reach = spot * short_strike_em_mult * expected_move_pct(iv[day], dte)
        wins += int(abs(underlying[expiry] - spot) <= reach)
        total += 1
    return {
        "win_rate": wins / total if total else float("nan"), "n_wins": wins, "n_trades": total,
        "dte": dte, "em_mult": short_strike_em_mult,
    }


def breakeven_win_rate(tp_frac: float, sl_frac: float) -> float:
    """Part of the trades that must win if a win earns ``tp_frac`` and a loss costs ``sl_frac``."""
    return sl_frac / (sl_frac + tp_frac)


def main() -> int:
    parser = argparse.ArgumentParser(description="How often did the price stay between the short strikes?")
    parser.add_argument("csv", metavar="CSV", help="CSV file with the columns date, close, vix")
    options = parser.parse_args()
    try:
        underlying, iv = load_data(options.csv)
    except (ValueError, OSError) as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 2

    print("VIX is used in place of real option prices.")
    print(f"Period: {underlying.index[0]:%Y-%m-%d} to {underlying.index[-1]:%Y-%m-%d}, {len(underlying)} trading days\n")
    print("Days  Expected moves  Stayed inside  Trades")
    for dte in (1, 2, 3, 5):
        for em_mult in (0.75, 1.00, 1.25):
            result = backtest_win_rate(underlying, iv, dte=dte, short_strike_em_mult=em_mult)
            print(f"{dte:>4}  {em_mult:>14.2f}  {result['win_rate']:>13.1%}  {result['n_trades']:>6}")
    needed = breakeven_win_rate(0.50, 1.25)
    print(f"\nWith the current exits (half of the credit, or a loss of 1.25 times it), {needed:.1%} of the trades must win")
    print("to come out even, before costs. The table holds every trade to expiry, so the two are not the same measure.")
    print("Trades from days next to each other overlap; they are not independent.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
