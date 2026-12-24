"""Stopped at any point and started again: never two orders, never a lost position."""

import os
import subprocess
import sys

import pytest

import run_cycle
from evaluation.scripted_gateway import ScriptedGateway
from evaluation.store import SqliteCyclePersistence
from execution.sim_broker import SimBroker
from tests.test_run_cycle import DAYS, MODELS, ROOT, reopen


class Stopped(BaseException):
    """The program ends here. Not an Exception, so nothing in the program can catch it."""


class StopAt:
    """Counts the calls to the broker and the store, and stops before or after one of them."""

    def __init__(self, number, after):
        self.number, self.after, self.count = number, after, 0

    def wrap(self, original):
        stop = self

        class Wrapped(original):
            pass

        def counting(name):
            method = getattr(original, name)

            def call(self, *args, **kwargs):
                stop.count += 1
                here = stop.count == stop.number
                if here and not stop.after:
                    raise Stopped
                result = method(self, *args, **kwargs)
                if here:
                    raise Stopped
                return result
            return call

        for name in ("submit_order", "cancel_order", "find_order_by_client_order_id", "save", "save_order"):
            if hasattr(original, name):
                setattr(Wrapped, name, counting(name))
        return Wrapped


def run(folder, monkeypatch, stop=None):
    with monkeypatch.context() as patch:
        if stop:
            patch.setattr(run_cycle, "SimBroker", stop.wrap(SimBroker))
            patch.setattr(run_cycle, "SqliteCyclePersistence", stop.wrap(SqliteCyclePersistence))
        return run_cycle.replay(DAYS / "approved.json", ScriptedGateway(MODELS / "approved.json"), folder)


def test_stopped_before_and_after_every_step(tmp_path, monkeypatch):
    whole = StopAt(0, False)
    run(tmp_path / "whole", monkeypatch, whole)
    assert whole.count >= 8
    expected = [(o.client_order_id, o.status, o.filled_qty) for o in reopen(tmp_path / "whole")[1]]
    for number in range(1, whole.count + 1):
        for after in (False, True):
            folder = tmp_path / f"{number}-{after}"
            with pytest.raises(Stopped):
                run(folder, monkeypatch, StopAt(number, after))
            outcome = run(folder, monkeypatch)
            broker = SimBroker([], quotes=dict, clock=None, state_path=folder / "broker.json")
            sent = [order["client_order_id"] for order in broker._state["orders"]]
            assert len(sent) == len(set(sent)) == 2, (number, after, sent)
            assert outcome.still_open is False and broker.get_positions() == []
            assert [(o.client_order_id, o.status, o.filled_qty) for o in reopen(folder)[1]] == expected


@pytest.mark.parametrize("node", ["evidence", "candidates", "bull", "chief", "risk_gate"])
def test_stopped_inside_the_decision(tmp_path, monkeypatch, node):
    from orchestrator import nodes

    def stop(*_, **__):
        raise Stopped
    with monkeypatch.context() as patch:
        patch.setattr(nodes, f"node_{node}", stop)
        with pytest.raises(Stopped):
            run(tmp_path, monkeypatch)
    outcome = run(tmp_path, monkeypatch)
    assert outcome.decision == "approved" and outcome.still_open is False
    assert len(reopen(tmp_path)[1]) == 2


def test_a_killed_process_goes_on_where_it_stopped(tmp_path):
    code = f"""
import os, run_cycle
from execution.sim_broker import SimBroker
class Killed(SimBroker):
    def submit_order(self, *a, **k):
        super().submit_order(*a, **k)
        os._exit(9)
run_cycle.SimBroker = Killed
from evaluation.scripted_gateway import ScriptedGateway
from pathlib import Path
run_cycle.replay(Path(r"{DAYS / 'approved.json'}"), ScriptedGateway(Path(r"{MODELS / 'approved.json'}")), Path(r"{tmp_path}"))
"""
    environment = os.environ | {"PYTHONPATH": str(ROOT)}
    assert subprocess.run([sys.executable, "-c", code], env=environment).returncode == 9
    assert reopen_orders(tmp_path)[0].status == "saved"
    outcome = run_cycle.replay(DAYS / "approved.json", ScriptedGateway(MODELS / "approved.json"), tmp_path)
    assert outcome.still_open is False
    assert [(o.purpose, o.status) for o in reopen(tmp_path)[1]] == [("open", "filled"), ("close", "filled")]


def reopen_orders(folder):
    return SqliteCyclePersistence(folder / "cycles.db").orders(run_cycle.SIM_ACCOUNT)


def test_two_runs_at_the_same_time_are_refused(tmp_path):
    with run_cycle.only_one_run(tmp_path):
        with pytest.raises(RuntimeError, match="already running"):
            with run_cycle.only_one_run(tmp_path):
                pass
    with run_cycle.only_one_run(tmp_path):
        pass
