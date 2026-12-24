"""
One full cycle: read the data, debate, check the risk, send the order, watch it, close it.

    python run_cycle.py --replay fixtures/days/approved.json

That needs no key, no account and no network. See README.md for the other options.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import logging
import os
import sqlite3
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agents.risk_manager import RiskManager
from data_engine.market_time import market_date
from data_engine.quant_engine import QuantEngine
from data_engine.recorded import RecordedEvidenceGatherer
from evaluation.report import build_report, summarize
from evaluation.scripted_gateway import ScriptedGateway
from evaluation.store import SqliteCyclePersistence
from execution.broker import AccountFigureMissing, AlpacaBroker, AlpacaConcreteBroker
from execution.monitor import PositionMonitor
from execution.order_dispatcher import OrderDispatcher
from execution.sim_broker import SimBroker, SimEvent
from orchestrator import (
    CycleState,
    DefaultTradingMandate,
    XSPCandidateBuilder,
    compile_graph,
    make_thread_config,
    nodes,
)
from orchestrator.graph import create_sqlite_checkpointer

ROOT = Path(__file__).resolve().parent
SIM_ACCOUNT = "PA-SIM"
WATCH_EVERY_SECONDS = 30


@dataclass
class Outcome:
    cycle: CycleState
    decision: str  # "approved", "rejected" (by a risk rule) or "no trade"
    reason: str
    still_open: bool


@contextmanager
def only_one_run(folder: Path) -> Iterator[None]:
    """Two runs on one folder could both decide to trade. The lock ends with the process."""
    folder.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(folder / "lock.db", timeout=0, isolation_level=None)) as lock:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            raise RuntimeError(f"a cycle is already running in {folder}") from exc
        yield


def account_folder(account_id: str) -> Path:
    """Where the lock of a paper account is, whatever --state says. The name does not show the number."""
    # shortcut: this holds for one copy of the repo, use a folder of the user if there will be more copies
    return ROOT / "state" / f"account-{hashlib.sha256(account_id.encode()).hexdigest()[:12]}"


def _decide(
    gatherer: RecordedEvidenceGatherer, gateway, broker: AlpacaBroker, store: SqliteCyclePersistence,
    clock: Callable[[], datetime], folder: Path,
) -> CycleState:
    """Run the graph once for this market day. After a stop it goes on from the last finished step."""
    cycle_id = f"{gatherer.day.as_of.astimezone(timezone.utc):%Y%m%d-%H%M}"
    saved = store.load(broker.account_id, cycle_id)
    if saved:
        return saved
    nodes.set_gateway(gateway)
    checkpoints = create_sqlite_checkpointer(folder / "graph.db")
    try:
        graph = compile_graph(
            mandate=DefaultTradingMandate(), gatherer=gatherer, builder=XSPCandidateBuilder(clock=clock),
            quant_engine=QuantEngine(), risk_manager=RiskManager(clock=clock), persistence=store,
            clock=clock, checkpointer=checkpoints,
        )
        config = make_thread_config(broker.account_id, cycle_id)
        fresh = CycleState(alpaca_account_id=broker.account_id, cycle_id=cycle_id, started_at=clock())
        unfinished = graph.get_state(config).next
        return CycleState.model_validate(graph.invoke(None if unfinished else fresh, config))
    finally:
        checkpoints.conn.close()


def _open_position(
    cycle: CycleState, broker: AlpacaBroker, store: SqliteCyclePersistence, clock: Callable[[], datetime]
) -> None:
    """Send the approved order, once. Without a saved cycle nothing is sent."""
    if summarize(cycle)[0] != "approved" or not cycle.persisted:
        return

    def note(text: str) -> None:
        store.add_event(cycle.alpaca_account_id, cycle.cycle_id, clock(), "error", text)

    earlier = [order for order in store.orders(broker.account_id) if order.cycle_id == cycle.cycle_id]
    if any(order.broker_order_id for order in earlier):
        return  # the broker has it already
    market_open = broker.is_market_open()
    if not market_open:
        why = "The broker did not answer about the market" if market_open is None else "The market is closed"
        note(f"{why}: the order was not sent")
        return
    # Two spreads with a common contract cancel each other out at the broker, and then neither closes as one order.
    if not earlier:
        wanted = {leg.symbol for leg in cycle.risk_decision.order_intent.legs}
        try:
            shared = wanted & PositionMonitor(broker, store, clock=clock).symbols_in_use()
        except Exception as exc:  # noqa: BLE001 — without an answer nothing is sent, and the watch goes on
            note(f"The broker did not say what is open, so the order was not sent: {exc}")
            return
        if shared:
            note(f"Already in use by another trade, so the order was not sent: {', '.join(sorted(shared))}")
            return
    result = OrderDispatcher(broker, clock=clock, store=store, cycle_id=cycle.cycle_id).dispatch(cycle.risk_decision)
    if result.error or result.rejected_reason:
        note(f"Sending the opening order failed: {result.error or result.rejected_reason}")


class ReplayClock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _watch(monitor: PositionMonitor, clock: ReplayClock, quotes: dict, later: list) -> bool:
    """Look at the position now and at every later moment in the file."""
    still_open = monitor.run_once()
    for step in later:
        if step.as_of > clock.now:
            clock.now = step.as_of
            quotes.clear()
            quotes.update(step.quotes)
            still_open = monitor.run_once()
    return still_open


def replay(path: Path, gateway, folder: Path) -> Outcome:
    """A whole cycle on a day file with the simulated broker."""
    gatherer = RecordedEvidenceGatherer(path)
    day = gatherer.day
    clock, quotes = ReplayClock(day.as_of), {q.symbol: (q.bid, q.ask) for q in day.chain.quotes}
    with only_one_run(folder):
        store = SqliteCyclePersistence(folder / "cycles.db")
        broker = SimBroker(
            [SimEvent.model_validate(event) for event in day.broker], quotes=lambda: quotes, clock=clock,
            account_id=SIM_ACCOUNT, state_path=folder / "broker.json",
        )
        monitor = PositionMonitor(broker, store, clock=clock)
        monitor.run_once()  # what is open already comes first
        cycle = _decide(gatherer, gateway, broker, store, clock, folder)
        _open_position(cycle, broker, store, clock)
        still_open = _watch(monitor, clock, quotes, day.later)
    return Outcome(cycle, *summarize(cycle), still_open)


def paper_account(broker: AlpacaBroker, store: SqliteCyclePersistence, now: datetime) -> dict:
    """The account figures for the risk rules, from the broker and the saved orders."""
    account, orders = broker.get_account(), store.orders(broker.account_id)
    results = {o.client_order_id: o.filled_price for o in orders if o.purpose == "open"}
    week = sum(
        -(results[o.parent] + o.filled_price) * 100 * o.filled_qty for o in orders
        if o.created_at > now - timedelta(days=7) and o.filled_price is not None and results.get(o.parent) is not None
    )
    rejections = 0
    cycle = store.latest(broker.account_id)
    if cycle and market_date(cycle.completed_at) == market_date(now) and summarize(cycle)[0] == "rejected":
        rejections = cycle.risk_proposal.consecutive_rejections + 1
    today = account.equity / account.last_equity - 1
    return {
        "buying_power": account.buying_power,
        "equity": account.equity,
        # Money the broker holds back for open spreads
        "current_exposure_pct": min(1.0, max(0.0, 1 - account.buying_power / account.equity)),
        "daily_realized_pnl_pct": today,
        "week_realized_pnl_pct": min(today, week / account.equity),
        "open_positions": PositionMonitor(broker, store, clock=lambda: now).open_contracts(),
        "consecutive_rejections": rejections,
    }


def paper(path: Path | None, gateway, folder: Path) -> Outcome | None:
    """On the Alpaca paper account. Without a file it only watches and closes what is open."""
    broker = AlpacaConcreteBroker(
        api_key=_setting("ALPACA_API_KEY"), api_secret=_setting("ALPACA_API_SECRET_KEY"),
        base_url=_setting("ALPACA_API_BASE_URL"), account_id=_setting("ALPACA_ACCOUNT_ID"),
    )

    def clock() -> datetime:
        return datetime.now(timezone.utc)

    with only_one_run(folder), only_one_run(account_folder(broker.account_id)):
        store = SqliteCyclePersistence(folder / "cycles.db")
        gatherer = None
        if path:
            gatherer = RecordedEvidenceGatherer(path, account=lambda _: paper_account(broker, store, clock()))
            if gatherer.day.generated:
                raise ValueError(f"{path} holds generated prices; they must not reach the paper account")
        waiting = False
        while True:
            try:
                broker.get_account()  # stops here if the keys belong to a live or another account
                break
            except AccountFigureMissing as exc:
                print(f"No new trade: {exc}. Open positions are still watched.", file=sys.stderr)
                gatherer = None
                break
            except (RuntimeError, OSError) as exc:
                if not store.orders(broker.account_id):
                    raise
                if not waiting:
                    why = str(exc).removesuffix("; try again later")
                    print(f"Waiting: {why}. A position may be open, so Alpaca is asked again every "
                          f"{WATCH_EVERY_SECONDS} seconds.", file=sys.stderr)
                waiting = True
                time.sleep(WATCH_EVERY_SECONDS)
        monitor, cycle = PositionMonitor(broker, store, clock=clock), None
        monitor.run_once()
        if gatherer:
            cycle = _decide(gatherer, gateway, broker, store, clock, folder)
            _open_position(cycle, broker, store, clock)
        while monitor.run_once():
            time.sleep(WATCH_EVERY_SECONDS)
    return Outcome(cycle, *summarize(cycle), False) if cycle else None


def _setting(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise ValueError(f"{name} is not set; see .env.example")
    return value


def _gateway(kind: str, day: Path, max_usd: float):
    if kind == "live":
        _setting("ANTHROPIC_API_KEY")
        from model_gateway import ModelGateway

        return ModelGateway(max_usd=max_usd)
    return ScriptedGateway(ROOT / "fixtures" / "models" / f"{day.stem}.json")


def new_folder(parent: Path, now: datetime) -> Path:
    """A folder of its own for each run, also for runs that start in the same second."""
    parent.mkdir(parents=True, exist_ok=True)
    for number in itertools.count(1):
        folder = parent / (f"{now:%Y%m%d-%H%M%S}" + (f"-{number}" if number > 1 else ""))
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            continue


def main() -> int:
    parser = argparse.ArgumentParser(description="Run one full trading cycle on files or on a paper account.")
    parser.add_argument("--replay", type=Path, metavar="FILE", help="market day, for example fixtures/days/approved.json")
    parser.add_argument("--model", choices=["scripted", "live"], default="scripted")
    parser.add_argument("--broker", choices=["sim", "paper"], default="sim")
    parser.add_argument("--max-usd", type=float, default=1.00, help="most that live model calls may cost")
    parser.add_argument("--state", type=Path, metavar="FOLDER", help="continue a run that was stopped")
    options = parser.parse_args()
    if options.broker == "sim" and not options.replay:
        parser.error("--replay FILE is needed with the simulated broker")
    if options.broker == "paper" and options.replay and options.model == "scripted":
        parser.error("written answers never trade on the paper account: add --model live")
    logging.basicConfig(level=logging.ERROR, format="%(levelname)s %(name)s: %(message)s")

    started = datetime.now(timezone.utc)
    try:
        if options.model == "live" or options.broker == "paper":
            from dotenv import load_dotenv

            load_dotenv(ROOT / ".env")
        gateway = _gateway(options.model, options.replay, options.max_usd) if options.replay else None
        if options.state:
            folder = options.state
        elif options.broker == "paper":
            folder = ROOT / "state" / "paper"
        else:
            folder = new_folder(ROOT / "state", datetime.now())
        outcome = (paper if options.broker == "paper" else replay)(options.replay, gateway, folder)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 2

    store = SqliteCyclePersistence(folder / "cycles.db")
    account = os.environ["ALPACA_ACCOUNT_ID"] if options.broker == "paper" else SIM_ACCOUNT
    reports = [outcome.cycle.cycle_id] if outcome else []
    if outcome is None:
        for event in store.events(account, "none"):  # these belong to no cycle, so no report shows them
            if event["at"] >= started:
                print(f"{event['at']:%Y-%m-%d %H:%M} UTC  {event['text']}")
        print("Nothing is open any more.")
    else:
        print(f"Decision: {outcome.decision}\nReason: {outcome.reason}")
        for event in store.events(account, outcome.cycle.cycle_id):
            print(f"{event['at']:%Y-%m-%d %H:%M} UTC  {event['text']}")
        if outcome.still_open:
            print("The data ends while a position is still open.")
        if options.model == "live":
            print(f"Model calls cost about ${gateway.spent_usd:.4f}")
    if options.broker == "paper":  # the watch may have closed what an earlier run opened
        reports += [order.cycle_id for order in store.orders(account)]
    for cycle_id in dict.fromkeys(reports):
        try:
            if store.load(account, cycle_id):  # a position this program did not open may have no saved cycle
                report = folder / f"report-{cycle_id}.html"
                report.write_text(build_report(store, account, cycle_id), encoding="utf-8")
                print(f"Report: {report}")
        except Exception as exc:  # noqa: BLE001 — an old cycle can fail in many ways; the others still get a report
            print(f"No report for cycle {cycle_id}: {type(exc).__name__}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
