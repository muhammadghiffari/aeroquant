"""The whole flow from one command, on files."""

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import run_cycle
from evaluation.scripted_gateway import ScriptedGateway
from evaluation.store import SqliteCyclePersistence

ROOT = Path(__file__).resolve().parents[1]
DAYS, MODELS = ROOT / "fixtures" / "days", ROOT / "fixtures" / "models"


class NoModel:
    """Every call to a model fails."""

    def generate(self, **_):
        raise ConnectionError("no model answers")


def replay(name, folder, gateway=None):
    day = DAYS / f"{name}.json" if isinstance(name, str) else name
    return run_cycle.replay(day, gateway or ScriptedGateway(MODELS / f"{day.stem}.json"), folder)


def reopen(folder):
    store = SqliteCyclePersistence(folder / "cycles.db")
    cycle = store.latest(run_cycle.SIM_ACCOUNT)
    return cycle, store.orders(run_cycle.SIM_ACCOUNT), store.events(run_cycle.SIM_ACCOUNT, cycle.cycle_id)


@pytest.mark.parametrize(("name", "decision", "closed_because"), [
    ("approved", "approved", "take_profit"),
    ("stop-loss", "approved", "stop_loss"),
    ("close-to-expiry", "approved", "forced_close"),
    ("low-volatility", "no trade", None),
    ("wide-spread", "rejected", None),
    ("old-data", "no trade", None),
    ("loss-limit", "rejected", None),
])
def test_every_day_runs_from_data_to_a_closed_position(tmp_path, name, decision, closed_because):
    outcome = replay(name, tmp_path)
    assert (outcome.decision, outcome.still_open) == (decision, False)
    cycle, orders, _ = reopen(tmp_path)
    assert cycle.evidence or name == "old-data"
    if closed_because:
        assert [(o.purpose, o.reason, o.status, o.filled_qty) for o in orders] == [
            ("open", "", "filled", 1), ("close", closed_because, "filled", 1)]
        assert cycle.chief_report and cycle.bull_report and cycle.risk_decision.checks
    else:
        assert orders == [] and outcome.reason


def test_the_same_day_gives_the_same_result_twice(tmp_path):
    def everything(folder):
        replay("approved", folder)
        cycle, orders, events = reopen(folder)
        return cycle.model_dump_json(), orders, events
    assert everything(tmp_path / "one") == everything(tmp_path / "two")


def with_script(tmp_path, *events):
    day = json.loads((DAYS / "approved.json").read_text(encoding="utf-8"))
    day["broker"] = list(events)
    path = tmp_path / "approved.json"
    path.write_text(json.dumps(day), encoding="utf-8")
    return path


def test_an_order_that_is_not_filled_ends_without_a_position(tmp_path):
    outcome = replay(with_script(tmp_path, {"kind": "no_fill"}), tmp_path / "run")
    _, orders, _ = reopen(tmp_path / "run")
    assert outcome.still_open is False and [(o.purpose, o.status) for o in orders] == [("open", "canceled")]


def test_a_refused_order_ends_without_a_position(tmp_path):
    outcome = replay(with_script(tmp_path, {"kind": "refuse"}), tmp_path / "run")
    _, orders, events = reopen(tmp_path / "run")
    assert outcome.still_open is False and [o.status for o in orders] == ["not_sent"]
    assert any("refused" in event["text"] for event in events)


def test_a_position_is_closed_before_expiry_even_if_every_model_call_fails(tmp_path, monkeypatch):
    # The first run opens a position and stops there.
    monkeypatch.setattr(run_cycle, "_watch", lambda *_: True)
    assert replay("close-to-expiry", tmp_path).still_open
    monkeypatch.undo()
    # A later run on the same account, in which no model answers.
    day = json.loads((DAYS / "close-to-expiry.json").read_text(encoding="utf-8"))
    later = day["later"][0]
    day["as_of"] = day["chain"]["as_of"] = later["as_of"]
    path = tmp_path / "later.json"
    path.write_text(json.dumps(day), encoding="utf-8")
    outcome = replay(path, tmp_path, NoModel())
    cycle, orders, _ = reopen(tmp_path)
    assert outcome.decision == "no trade" and "no model answers" in outcome.reason
    assert cycle.is_failure() and outcome.still_open is False
    assert [(o.purpose, o.reason, o.status) for o in orders] == [
        ("open", "", "filled"), ("close", "forced_close", "filled")]


def test_no_model_is_asked_on_a_day_without_a_candidate(tmp_path):
    assert "volatility is too low" in replay("low-volatility", tmp_path, NoModel()).reason


# --- the command itself ----------------------------------------------------------------


def command(*arguments, **environment):
    names = ("SYSTEMROOT", "PATH", "TEMP", "TMP", "HOME", "USERPROFILE")
    clean = {name: os.environ[name] for name in names if name in os.environ}
    return subprocess.run(
        [sys.executable, "run_cycle.py", *map(str, arguments)], cwd=ROOT, capture_output=True, text=True,
        encoding="utf-8", env=clean | {"PYTHONIOENCODING": "utf-8", "PYTHON_DOTENV_DISABLED": "1"} | environment,
    )


def test_the_command_needs_no_key_and_no_settings(tmp_path):
    done = command("--replay", "fixtures/days/approved.json", "--state", tmp_path)
    assert done.returncode == 0, done.stderr
    assert "Decision: approved" in done.stdout and "take profit" in done.stdout


@pytest.mark.parametrize("environment", [
    {"ALPACA_API_BASE_URL": "https://api.alpaca.markets", "ALPACA_ACCOUNT_ID": "PA1"},
    {"ALPACA_API_BASE_URL": "https://paper-api.alpaca.markets", "ALPACA_ACCOUNT_ID": "123456"},
])
def test_a_live_address_or_account_stops_the_command(environment):
    keys = {"ALPACA_API_KEY": "k", "ALPACA_API_SECRET_KEY": "s"}
    done = command("--broker", "paper", **keys, **environment)
    assert done.returncode == 2 and "paper" in done.stderr


def test_made_up_prices_never_reach_the_paper_account():
    done = command("--broker", "paper", "--replay", "fixtures/days/approved.json", "--model", "live",
                   ANTHROPIC_API_KEY="k", ALPACA_API_KEY="k", ALPACA_API_SECRET_KEY="s", ALPACA_ACCOUNT_ID="PA1",
                   ALPACA_API_BASE_URL="https://paper-api.alpaca.markets")
    assert done.returncode == 2 and "generated" in done.stderr


def test_live_models_without_a_key_stop_with_a_clear_message():
    done = command("--replay", "fixtures/days/approved.json", "--model", "live")
    assert done.returncode == 2 and "ANTHROPIC_API_KEY" in done.stderr


def test_over_the_clock_change_the_position_is_closed_on_the_right_day(tmp_path):
    """Opened on Friday 30 October. New York changes its clock on Sunday. The options end on Monday."""
    from tools.make_day import make_day

    friday = datetime(2026, 10, 30, 14, 30, tzinfo=timezone.utc)
    day = make_day("Over the clock change", start=friday, days_to_expiry=3, later=(
        (datetime(2026, 10, 30, 19, 30, tzinfo=timezone.utc), 600.0, 0.23),  # Friday 15:30, summer time
        (datetime(2026, 11, 2, 14, 15, tzinfo=timezone.utc), 599.0, 0.40),  # Monday 09:15, winter time: closed
        (datetime(2026, 11, 2, 14, 45, tzinfo=timezone.utc), 599.0, 0.40),  # Monday 09:45: open
    ))
    path = tmp_path / "approved.json"
    path.write_text(json.dumps(day), encoding="utf-8")
    outcome = replay(path, tmp_path / "run")
    _, orders, _ = reopen(tmp_path / "run")
    assert outcome.cycle.risk_proposal.spread.dte == 3
    assert orders[1].reason == "forced_close" and orders[1].status == "filled"
    assert orders[1].created_at == datetime(2026, 11, 2, 14, 45, tzinfo=timezone.utc)


def test_the_paper_account_figures_come_from_the_broker_and_the_saved_orders(tmp_path, monkeypatch):
    from execution.broker import AccountSnapshot
    from tests.test_monitor import NOW, Market

    market = Market(tmp_path)
    market.look(2.00, 0.90)  # stopped with a loss of 0.62 x 100 x 2 = $124
    monkeypatch.setattr(market.broker, "get_account", lambda: AccountSnapshot(
        buying_power=45_000, cash=0, portfolio_value=0, equity=50_000, last_equity=50_100,
        alpaca_account_id="PA-SIM", timestamp=NOW))
    figures = run_cycle.paper_account(market.broker, market.store, market.now)
    assert figures == {
        "buying_power": 45_000, "equity": 50_000, "current_exposure_pct": pytest.approx(0.1),
        "daily_realized_pnl_pct": pytest.approx(-100 / 50_100), "week_realized_pnl_pct": pytest.approx(-124 / 50_000),
        "open_positions": 0, "consecutive_rejections": 0,
    }
    later = run_cycle.paper_account(market.broker, market.store, market.now + timedelta(days=8))
    assert later["week_realized_pnl_pct"] == later["daily_realized_pnl_pct"]


def test_rejections_on_the_same_day_are_counted(tmp_path):
    from tests.test_monitor import Market

    market = Market(tmp_path, [{"kind": "refuse"}])
    rejected = replay("loss-limit", tmp_path / "run").cycle

    def count(after):
        return run_cycle.paper_account(market.broker, market.store, rejected.completed_at + after)["consecutive_rejections"]

    assert count(timedelta(hours=1)) == 0
    market.store.save(rejected)
    assert count(timedelta(hours=1)) == 1
    proposal = rejected.risk_proposal.model_copy(update={"consecutive_rejections": 1})
    market.store.save(rejected.model_copy(update={
        "cycle_id": "second", "risk_proposal": proposal, "completed_at": rejected.completed_at + timedelta(hours=1)}))
    assert count(timedelta(hours=2)) == 2
    assert count(timedelta(days=1)) == 0  # a new day starts at zero


def held_positions(market, trades=(), strays=None):
    """Condors of this program with these contract counts, all on one expiry, and positions of somebody else."""
    from evaluation.store import OrderRecord
    from tests.test_monitor import NOW

    market.broker._state["held"] = {}
    held = market.broker._state["held"]
    for number, quantity in enumerate(trades):
        legs = [(f"XSP261009{kind}{strike + number:05d}000", side, 1) for kind, strike, side in (
            ("P", 585, "SELL"), ("P", 560, "BUY"), ("C", 610, "SELL"), ("C", 640, "BUY"))]
        market.store.save_order(OrderRecord(
            account_id="PA-SIM", client_order_id=f"condor-{number}", cycle_id="c1", purpose="open", quantity=quantity,
            legs=legs, limit_price=-0.4, created_at=NOW, expires_at=NOW, status="filled", filled_qty=quantity,
            filled_price=-0.4))
        held.update({symbol: quantity if side == "BUY" else -quantity for symbol, side, _ in legs})
    for symbol, quantity in (strays or {}).items():
        held[symbol] = held.get(symbol, 0) + quantity
    return run_cycle.paper_account(market.broker, market.store, NOW)["open_positions"]


@pytest.mark.parametrize(("trades", "strays", "count"), [
    ((), {}, 0),
    ((1, 1, 1), {}, 3),  # one expiry
    ((1,) * 8, {}, 8),
    ((2, 1), {}, 3),
    ((1,), {"XSP261009P00550000": -1, "XSP261009C00650000": -1}, 3),  # two single legs beside a condor
    ((1,), {"XSP261009P00550000": -4, "XSP261009P00545000": 4}, 5),
    ((1,), {"XSP261009P00585000": -2}, 3),  # the same contract as in the condor
    ((), {"XSP261009P00550000": 3}, 0),  # bought legs only
])
def test_open_positions_are_counted_in_contracts(tmp_path, trades, strays, count):
    from tests.test_monitor import Market

    market = Market(tmp_path, [{"kind": "refuse"}])
    (refused,) = market.store.orders("PA-SIM")
    market.store.save_order(refused.model_copy(update={"status": "rejected"}))
    assert held_positions(market, trades, strays) == count


@pytest.mark.parametrize(("status", "filled", "count"), [
    ("saved", 0, 4), ("accepted", 0, 4),  # one filled condor and an order for three
    ("partially_filled", 1, 4),  # the filled one is not counted twice
    ("canceled", 1, 2), ("rejected", 0, 1),  # nothing more can come
])
def test_the_unfilled_rest_of_an_opening_order_counts_as_open(tmp_path, status, filled, count):
    from tests.test_monitor import Market

    market = Market(tmp_path, [{"kind": "refuse"}])
    (first,) = market.store.orders("PA-SIM")
    market.store.save_order(first.model_copy(update={"status": "rejected"}))
    held_positions(market, (1, 1))
    second = market.store.orders("PA-SIM")[-1]
    market.store.save_order(second.model_copy(update={"quantity": 3, "status": status, "filled_qty": filled}))
    for symbol, side, _ in second.legs:
        market.broker._state["held"][symbol] = filled if side == "BUY" else -filled
    assert run_cycle.paper_account(market.broker, market.store, second.created_at)["open_positions"] == count


def test_two_runs_in_the_same_second_get_their_own_folder(tmp_path):
    moment = datetime(2026, 10, 6, 14, 30, tzinfo=timezone.utc)
    first, second = run_cycle.new_folder(tmp_path, moment), run_cycle.new_folder(tmp_path, moment)
    assert first != second and first.is_dir() and second.is_dir()


# --- the gates just before an order is sent -------------------------------------------------


def approved_cycle(tmp_path):
    """An approved cycle for which nothing was sent yet, with an empty account."""
    from execution.sim_broker import SimBroker

    replay("approved", tmp_path / "first")
    cycle, _, _ = reopen(tmp_path / "first")
    store = SqliteCyclePersistence(tmp_path / "empty.db")
    now = [cycle.completed_at]
    quotes = {leg.symbol: (leg.bid_price, leg.ask_price) for leg in cycle.risk_proposal.spread.legs}
    broker = SimBroker([], quotes=lambda: quotes, clock=lambda: now[0])
    return cycle, broker, store, now


def test_an_approved_cycle_is_sent(tmp_path):
    cycle, broker, store, now = approved_cycle(tmp_path)
    run_cycle._open_position(cycle, broker, store, lambda: now[0])
    assert len(broker.get_positions()) == 4


def test_a_cycle_that_was_not_saved_is_not_sent(tmp_path):
    cycle, broker, store, now = approved_cycle(tmp_path)
    run_cycle._open_position(cycle.model_copy(update={"persisted": False}), broker, store, lambda: now[0])
    assert broker.get_positions() == [] and store.orders("PA-SIM") == []


@pytest.mark.parametrize(("answer", "text"), [
    (False, "The market is closed: the order was not sent"),
    (None, "The broker did not answer about the market: the order was not sent"),
])
def test_nothing_is_opened_while_the_market_is_closed(tmp_path, monkeypatch, answer, text):
    cycle, broker, store, now = approved_cycle(tmp_path)
    monkeypatch.setattr(broker, "is_market_open", lambda: answer)
    run_cycle._open_position(cycle, broker, store, lambda: now[0])
    assert broker.get_positions() == [] and store.orders("PA-SIM") == []
    assert [event["text"] for event in store.events("PA-SIM", cycle.cycle_id)] == [text]


@pytest.mark.parametrize(("seconds", "asked"), [
    (59, 6),  # five answers in 295 seconds, so the chief is still asked
    (60, 5),  # five answers in 300 seconds: the time is over
    (160, 2),  # over after the first two agents
])
def test_the_debate_ends_after_five_minutes(tmp_path, seconds, asked):
    from execution.sim_broker import SimBroker

    gatherer = run_cycle.RecordedEvidenceGatherer(DAYS / "approved.json")
    clock, roles = run_cycle.ReplayClock(gatherer.day.as_of), []

    class Slow(ScriptedGateway):
        def generate(self, **request):
            roles.append(request["role"])
            clock.now += timedelta(seconds=seconds)
            return super().generate(**request)

    store = SqliteCyclePersistence(tmp_path / "cycles.db")
    broker = SimBroker([], quotes=dict, clock=clock)
    cycle = run_cycle._decide(gatherer, Slow(MODELS / "approved.json"), broker, store, clock, tmp_path)
    decision, reason = run_cycle.summarize(cycle)
    assert len(roles) == asked and decision != "approved" and cycle.persisted
    assert ("the debate took longer than 5 minutes" in reason) is (asked < 6)


def test_the_news_analyst_can_stop_the_trade(tmp_path):
    class Alarm(ScriptedGateway):
        def generate(self, **request):
            answer = super().generate(**request)
            report = answer[0] if isinstance(answer, tuple) else answer
            if hasattr(report, "circuit_breaker_active"):
                report = report.model_copy(update={
                    "circuit_breaker_active": True, "circuit_breaker_reason": "central bank decision today"})
                return (report, *answer[1:]) if isinstance(answer, tuple) else report
            return answer
    outcome = replay("approved", tmp_path, Alarm(MODELS / "approved.json"))
    assert outcome.decision != "approved" and "central bank" in outcome.reason
    assert reopen(tmp_path)[1] == []


def test_a_second_trade_never_shares_a_contract_with_an_open_one(tmp_path, monkeypatch):
    """Two spreads with a common contract cancel each other out at the broker and cannot be closed as one order."""
    import tools.make_day as maker

    def day(name, start, spot, later=()):
        monkeypatch.setattr(maker, "SPOT", spot)
        path = tmp_path / name
        path.write_text(json.dumps(maker.make_day(name, start=start, later=later)), encoding="utf-8")
        return run_cycle.replay(path, ScriptedGateway(MODELS / "approved.json"), tmp_path / "run")

    assert day("a.json", maker.START, 600.0).still_open
    second = maker.START + timedelta(hours=2)
    last = datetime(2026, 10, 8, 19, 30, tzinfo=timezone.utc)
    outcome = day("b.json", second, 595.0, ((second + timedelta(hours=1), 595.0, 0.23), (last, 595.0, 0.23)))
    _, orders, _ = reopen(tmp_path / "run")
    assert [(o.purpose, len(o.legs)) for o in orders] == [("open", 4), ("close", 4)]
    notes = SqliteCyclePersistence(tmp_path / "run" / "cycles.db").events("PA-SIM", outcome.cycle.cycle_id)
    assert outcome.still_open is False and any("Already in use" in note["text"] for note in notes)


def test_without_an_answer_about_open_positions_nothing_is_sent(tmp_path, monkeypatch):
    cycle, broker, store, now = approved_cycle(tmp_path)

    def fail():
        raise ConnectionError("offline")
    monkeypatch.setattr(broker, "get_positions", fail)
    run_cycle._open_position(cycle, broker, store, lambda: now[0])
    assert store.orders("PA-SIM") == []


def test_the_order_and_the_settings_hold_no_second_copy_of_the_exit_rule():
    """Only DefaultExitPolicy decides about profit and stop. Another number would look as if it did."""
    from agents.risk_manager import OrderIntent, RiskParams

    for unused in ("tp_frac", "sl_frac", "min_loss_pct", "iv_rank_entry_threshold"):
        with pytest.raises(TypeError):
            RiskParams(**{unused: 1.0})
    assert not {"tp_credit_threshold", "sl_credit_threshold"} & set(OrderIntent.model_fields)


def test_a_cycle_saved_before_the_audit_still_loads(tmp_path):
    from evaluation.report import build_report

    cycle_id = replay("approved", tmp_path).cycle.cycle_id
    store = SqliteCyclePersistence(tmp_path / "cycles.db")
    new = store.load("PA-SIM", cycle_id)
    old = json.loads(new.model_dump_json())
    old["risk_decision"]["order_intent"] |= {"tp_credit_threshold": 0.5575, "sl_credit_threshold": -1.3938}
    with store._db:
        store._db.execute("UPDATE cycles SET state = ?", (json.dumps(old),))
    loaded = store.load("PA-SIM", cycle_id)
    assert loaded.risk_decision.order_intent.legs == new.risk_decision.order_intent.legs
    assert "Approved" in build_report(store, "PA-SIM", cycle_id)
