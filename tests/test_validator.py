"""The validator on a small series where the answer is known."""

import subprocess
import sys
from pathlib import Path

import pytest

from win_rate_validator import backtest_win_rate, breakeven_win_rate, load_data

ROOT = Path(__file__).resolve().parents[1]
# Two weeks, Monday 5 to Friday 16 October 2026. VIX 19.10 is a move of about 1% a day.
DAYS = ["05", "06", "07", "08", "09", "12", "13", "14", "15", "16"]


def write(tmp_path, closes, head="date,close,vix", vix="19.10"):
    path = tmp_path / "prices.csv"
    path.write_text("\n".join([head, *(f"2026-10-{d},{c},{vix}" for d, c in zip(DAYS, closes))]), encoding="utf-8")
    return path


def test_a_flat_market_wins_every_time(tmp_path):
    result = backtest_win_rate(*load_data(write(tmp_path, [100] * 10)), dte=1, short_strike_em_mult=1.0)
    assert (result["win_rate"], result["n_trades"]) == (1.0, 8)  # not from Friday to Saturday, not after the end


def test_a_jump_loses_only_on_the_days_it_falls_in(tmp_path):
    closes = [100, 100, 103, 103, 103, 103, 103, 103, 103, 103]  # up 3% on Wednesday 7
    result = backtest_win_rate(*load_data(write(tmp_path, closes)), dte=1, short_strike_em_mult=1.0)
    assert (result["n_wins"], result["n_trades"]) == (7, 8)


def test_days_to_expiry_are_calendar_days(tmp_path):
    # Three calendar days: Mon-Thu, Tue-Fri, Fri-Mon in both weeks where the end is a trading day.
    closes = [100, 100, 100, 100, 100, 110, 110, 110, 110, 110]  # the jump is over the weekend
    result = backtest_win_rate(*load_data(write(tmp_path, closes)), dte=3, short_strike_em_mult=1.0)
    # 5-8, 6-9, 9-12 (over the jump), 12-15, 13-16. Not 7-10 and 8-11: nothing expires on a weekend.
    assert (result["n_wins"], result["n_trades"]) == (4, 5)


def test_the_win_rate_that_is_needed():
    assert breakeven_win_rate(0.50, 1.25) == pytest.approx(0.714, abs=0.001)


@pytest.mark.parametrize(("change", "message"), [
    ({"head": "day,close,vix"}, "date, close, vix"),
    ({"closes": [100, "", 100]}, "empty"),
    ({"closes": [100, -1, 100]}, "above zero"),
    ({"vix": "inf"}, "above zero"),
])
def test_a_broken_file_is_refused(tmp_path, change, message):
    with pytest.raises(ValueError, match=message):
        load_data(write(tmp_path, **({"closes": [100, 100, 100]} | change)))


def test_a_day_that_comes_twice_is_refused(tmp_path):
    path = write(tmp_path, [100] * 3)
    path.write_text(path.read_text() + "\n2026-10-05,100,19", encoding="utf-8")
    with pytest.raises(ValueError, match="twice"):
        load_data(path)


def test_the_command_says_how_much_it_used_and_what_it_is_not(tmp_path):
    done = subprocess.run([sys.executable, "win_rate_validator.py", write(tmp_path, [100] * 10)], cwd=ROOT,
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert "VIX is used in place of real option prices" in done.stdout
    assert "2026-10-05 to 2026-10-16" in done.stdout
    row = next(line for line in done.stdout.splitlines() if line.split()[:2] == ["1", "1.00"])
    assert row.split()[-1] == "8"


def test_the_command_without_a_file_explains_itself():
    done = subprocess.run([sys.executable, "win_rate_validator.py"], cwd=ROOT, capture_output=True, text=True)
    assert done.returncode == 2 and "CSV" in done.stderr
