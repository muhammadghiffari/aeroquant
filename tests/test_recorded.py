"""Six market days from files, each with one expected decision and reason."""

import json
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest

from agents.risk_manager import RiskManager, RiskStatus
from data_engine.quant_engine import QuantEngine
from data_engine.recorded import DayFile, RecordedEvidenceGatherer
from orchestrator import CycleState, DefaultTradingMandate, XSPCandidateBuilder
from orchestrator.nodes import node_candidates, node_evidence, node_quant

ROOT = Path(__file__).resolve().parents[1]
DAYS = ROOT / "fixtures" / "days"


def decide(path):
    """Everything in the cycle that is plain code: evidence, sums, contracts, risk rules."""
    gatherer = RecordedEvidenceGatherer(path)

    def clock():
        return gatherer.day.as_of

    state = CycleState(alpaca_account_id="PA-SIM", cycle_id="cycle-1")
    state = node_evidence(state, gatherer=gatherer, clock=clock)
    state = node_quant(state, engine=QuantEngine(), clock=clock)
    state = node_candidates(
        state, builder=XSPCandidateBuilder(clock=clock), mandate=DefaultTradingMandate(), clock=clock
    )
    if not state.candidates:
        return "NO_TRADE", state.error or state.candidate_reason
    decision = RiskManager(clock=clock).evaluate(state.candidates[0].proposal)
    if decision.decision == RiskStatus.APPROVED:
        return "APPROVED", ""
    return "REJECTED", "; ".join(decision.reasons)


@pytest.mark.parametrize(("name", "decision", "reason"), [
    ("approved", "APPROVED", ""),
    ("close-to-expiry", "APPROVED", ""),
    ("stop-loss", "APPROVED", ""),
    ("low-volatility", "NO_TRADE", "volatility is too low"),
    ("wide-spread", "REJECTED", "bid-ask spread"),
    ("old-data", "NO_TRADE", "old data"),
    ("loss-limit", "REJECTED", "daily loss limit"),
])
def test_each_day_ends_with_its_decision_and_reason(name, decision, reason):
    found, why = decide(DAYS / f"{name}.json")
    assert (found, reason in why) == (decision, True), why


def test_old_data_says_how_old():
    assert "20 minutes old" in decide(DAYS / "old-data.json")[1]


def test_every_day_file_says_that_it_is_generated():
    files = sorted(DAYS.glob("*.json"))
    assert len(files) == 7
    for file in files:
        assert json.loads(file.read_text(encoding="utf-8"))["generated"] is True


def test_the_day_files_are_what_the_tool_makes(tmp_path):
    subprocess.run([sys.executable, "tools/make_day.py", str(tmp_path)], cwd=ROOT, check=True)
    for file in DAYS.glob("*.json"):
        assert (tmp_path / file.name).read_text(encoding="utf-8") == file.read_text(encoding="utf-8"), file.name


@pytest.fixture
def day():
    return json.loads((DAYS / "approved.json").read_text(encoding="utf-8"))


def write(tmp_path, day):
    path = tmp_path / "day.json"
    path.write_text(json.dumps(day), encoding="utf-8")
    return path


def test_generated_data_is_never_labelled_as_market_data(day, tmp_path):
    raw = RecordedEvidenceGatherer(write(tmp_path, day)).gather("XSP")
    assert raw["options_chain"]["source"] == "generated"
    assert raw["options_data_tier"] == "generated"


def test_a_file_cannot_set_the_trade_size(day, tmp_path):
    day["chain"]["quantity"] = 10
    with pytest.raises(ValueError, match="quantity"):
        RecordedEvidenceGatherer(write(tmp_path, day))


@pytest.mark.parametrize("change", [
    lambda day: day.pop("generated"),
    lambda day: day.pop("spot"),
    lambda day: day.update(spot=float("nan")),
    lambda day: day.update(spot=-1),
    lambda day: day["account"].pop("buying_power"),
    lambda day: day["chain"]["quotes"][0].update(bid=None),
    lambda day: day["chain"]["quotes"][0].update(symbol="nonsense"),
    lambda day: day.update(as_of="2026-10-06T14:30:00"),
])
def test_missing_or_broken_values_are_refused_and_never_filled_in(day, tmp_path, change):
    change(day)
    with pytest.raises(ValueError):
        RecordedEvidenceGatherer(write(tmp_path, day))


def test_a_history_that_stops_a_week_early_is_old_data(day, tmp_path):
    for field in ("closes", "iv_history"):
        day[field] = dict(list(day[field].items())[:-7])
    found, why = decide(write(tmp_path, day))
    assert found == "NO_TRADE" and "old data" in why


def test_a_high_volatility_yesterday_does_not_allow_a_trade_today(day, tmp_path):
    day["iv_history"].pop(max(day["iv_history"]))
    day["iv_history"][max(day["iv_history"])] = 0.26
    day["iv_atm"] = 0.16
    found, why = decide(write(tmp_path, day))
    assert found == "NO_TRADE" and "volatility is too low" in why


@pytest.mark.parametrize("value", [None, 0, float("nan"), float("inf")])
def test_a_volatility_of_now_that_is_missing_or_not_finite_is_refused(day, tmp_path, value):
    day["iv_atm"] = value
    with pytest.raises(ValueError, match="iv_atm"):
        RecordedEvidenceGatherer(write(tmp_path, day))


def test_fresh_quotes_do_not_hide_an_old_volatility(day, tmp_path):
    """Spot and iv_atm are from `as_of` of the file, the quotes from `as_of` of the chain."""
    path = write(tmp_path, day | {"as_of": "2026-10-06T14:20:00+00:00"})
    with pytest.raises(ValueError, match="old data: the volatility is 10 minutes older than the quotes"):
        RecordedEvidenceGatherer(path).gather("XSP")


@pytest.mark.parametrize(("rows", "expected"), [(252, "APPROVED"), (251, "NO_TRADE"), (31, "NO_TRADE")])
def test_less_than_a_year_of_volatility_gives_no_trade(day, tmp_path, rows, expected):
    day["iv_history"] = dict(list(day["iv_history"].items())[-rows:])
    found, why = decide(write(tmp_path, day))
    assert found == expected and (expected == "APPROVED" or f"{rows} days" in why), why


def test_a_file_with_more_news_than_the_analyst_reads_is_refused(day, tmp_path):
    day["news"] = [f"item {number}" for number in range(5)]
    assert len(RecordedEvidenceGatherer(write(tmp_path, day)).gather("XSP")["news"]) == 5
    day["news"].append("FOMC decision tomorrow")
    with pytest.raises(ValueError, match="news"):
        RecordedEvidenceGatherer(write(tmp_path, day))


def test_only_strikes_close_to_the_price_give_no_trade(day, tmp_path):
    day["chain"]["quotes"] = [q for q in day["chain"]["quotes"] if 593 <= int(q["symbol"][-8:]) / 1000 <= 607]
    found, why = decide(write(tmp_path, day))
    assert found == "NO_TRADE" and "no pair of contracts fits the target delta" in why


def test_the_account_can_come_from_somewhere_else():
    gatherer = RecordedEvidenceGatherer(DAYS / "approved.json", account=lambda base: base | {"open_positions": 6})
    assert gatherer.gather("XSP")["account_context"]["open_positions"] == 6


def test_the_later_quotes_come_after_the_start():
    day = DayFile.model_validate_json((DAYS / "approved.json").read_text(encoding="utf-8"))
    times = [day.as_of, *(step.as_of for step in day.later)]
    assert times == sorted(times) and times[-1] - times[0] > timedelta(days=1)
