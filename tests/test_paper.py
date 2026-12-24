"""The paper account from start to end: the real SDK, with made-up answers in the form Alpaca uses."""

import json
import logging
import subprocess
import sys
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests

import run_cycle
from evaluation.scripted_gateway import ScriptedGateway
from evaluation.store import SqliteCyclePersistence

ROOT = Path(__file__).resolve().parents[1]


class Alpaca:
    """Orders fill at once at the quotes. `late` is how often the list of positions is still the old one."""

    def __init__(self, quotes, account="PA1", late=0, refuse=None):
        self.refuse, self.interrupted = refuse, False
        self.now, self.quotes, self.account, self.late = datetime(2026, 10, 6, 14, 31, tzinfo=timezone.utc), quotes, account, late
        self.held, self.orders, self.sent, self.old_lists = {}, {}, [], []

    def request(self, _session, method, url, params=None, json=None, **_):
        status, data = self.answer(method, url.split("/v2")[1], params, json)
        response = requests.Response()
        response.status_code, response.url = status, url
        response._content = __import__("json").dumps(data).encode()
        return response

    def order(self, **fields):
        now = self.now.isoformat()
        return {
            "id": str(uuid.uuid4()), "client_order_id": str(uuid.uuid4()), "created_at": now, "updated_at": now,
            "submitted_at": now, "asset_class": "us_option", "order_type": "limit", "type": "limit", "side": "",
            "time_in_force": "day", "extended_hours": False, "order_class": "mleg", "symbol": "", "legs": None,
            "filled_avg_price": None, "status": "filled",
        } | fields

    def positions(self):
        return [{
            "asset_id": str(uuid.uuid4()), "symbol": symbol, "exchange": "", "asset_class": "us_option",
            "avg_entry_price": "1", "qty": str(quantity), "side": "long" if quantity > 0 else "short",
            "cost_basis": "1", "market_value": "1", "unrealized_pl": "0",
            "current_price": str(sum(self.quotes[symbol]) / 2),
        } for symbol, quantity in self.held.items() if quantity]

    def answer(self, method, path, params, body):
        now = self.now.isoformat()
        if path == "/account":
            if self.refuse:
                return self.refuse, {"code": self.refuse * 100000, "message": "refused"}
            return 200, {
                "id": str(uuid.uuid4()), "account_number": self.account, "status": "ACTIVE", "currency": "USD",
                "cash": "100000", "equity": "100000", "last_equity": "100000", "portfolio_value": "100000",
                "buying_power": "200000", "options_buying_power": "100000", "pattern_day_trader": False,
                "trading_blocked": False, "transfers_blocked": False, "account_blocked": False, "created_at": now,
                "trade_suspended_by_user": False, "multiplier": "2", "shorting_enabled": True}
        if path == "/clock":
            return 200, {"timestamp": now, "is_open": True, "next_open": now, "next_close": now}
        if path == "/positions":
            return 200, self.old_lists.pop() if self.old_lists else self.positions()
        if path == "/orders" and method == "POST":
            self.sent.append(body)
            self.old_lists = [self.positions()] * self.late
            quantity, legs = int(float(body["qty"])), []
            for leg in body.get("legs") or [body]:
                buy = leg["side"] == "buy"
                self.held[leg["symbol"]] = self.held.get(leg["symbol"], 0) + (quantity if buy else -quantity)
                legs.append(self.order(
                    symbol=leg["symbol"], side=leg["side"], qty=str(quantity), filled_qty=str(quantity), ratio_qty="1",
                    filled_avg_price=str(self.quotes[leg["symbol"]][buy]), position_intent=leg["position_intent"]))
            order = self.order(client_order_id=body["client_order_id"], qty=str(quantity), filled_qty=str(quantity),
                               legs=legs, limit_price=str(body["limit_price"]))
            self.orders[order["id"]] = order
            return 200, order
        if path.startswith("/orders:by_client"):
            found = [o for o in self.orders.values() if o["client_order_id"] == params["client_order_id"]]
            return (200, found[0]) if found else (404, {"code": 40410000, "message": "order not found"})
        return 200, self.orders[path.split("/")[2]]


@pytest.fixture
def start(tmp_path, monkeypatch):
    day = json.loads((ROOT / "fixtures" / "days" / "approved.json").read_text(encoding="utf-8"))
    day |= {"generated": False, "later": []}
    day["chain"]["data_tier"] = "indicative"
    path = tmp_path / "approved.json"
    path.write_text(json.dumps(day), encoding="utf-8")
    for name, value in {"API_KEY": "k", "API_SECRET_KEY": "s", "ACCOUNT_ID": "PA1",
                        "API_BASE_URL": "https://paper-api.alpaca.markets"}.items():
        monkeypatch.setenv(f"ALPACA_{name}", value)
    monkeypatch.setattr(run_cycle, "ROOT", tmp_path / "repo")  # the lock of the account goes there

    def run(replay=True, alpaca=None, command=(), **options):
        """`command` are the words after run_cycle.py; without them `paper` is called directly."""
        alpaca = alpaca or Alpaca({q["symbol"]: (q["bid"], q["ask"]) for q in day["chain"]["quotes"]}, **options)
        monkeypatch.setattr(requests.Session, "request", lambda *a, **k: alpaca.request(*a, **k))

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return alpaca.now
        monkeypatch.setattr(run_cycle, "datetime", Clock)

        def sleep(seconds):
            if alpaca.interrupted:
                raise KeyboardInterrupt
            # Every 30 seconds for the first ten minutes, then in steps of an hour, for at most five days.
            minutes = (alpaca.now - datetime(2026, 10, 6, 14, 31, tzinfo=timezone.utc)) / timedelta(minutes=1)
            alpaca.now += timedelta(seconds=seconds) if minutes < 10 or alpaca.late else timedelta(hours=1)
            if alpaca.late and 10 < minutes < 60:
                alpaca.now = datetime(2026, 10, 8, 19, 5, tzinfo=timezone.utc)
            assert minutes < 5 * 24 * 60, "the watch does not end"
        monkeypatch.setattr(run_cycle.time, "sleep", sleep)
        if command:
            monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
            monkeypatch.setattr("sys.argv", ["run_cycle.py", *command, "--state", str(tmp_path / "state")])
            outcome = run_cycle.main()
        else:
            gateway = ScriptedGateway(ROOT / "fixtures" / "models" / "approved.json")
            outcome = run_cycle.paper(path if replay else None, gateway, tmp_path / "state")
        return alpaca, outcome, SqliteCyclePersistence(tmp_path / "state" / "cycles.db").orders("PA1")
    return run


@pytest.mark.parametrize("late", [0, 3])
def test_one_order_opens_and_one_order_closes_before_expiry(start, late):
    alpaca, outcome, orders = start(late=late)
    assert outcome.decision == "approved" and outcome.still_open is False
    assert [len(body["legs"]) for body in alpaca.sent] == [4, 4]
    assert [(o.purpose, o.reason, o.status) for o in orders] == [("open", "", "filled"), ("close", "forced_close", "filled")]
    assert not any(alpaca.held.values())
    assert alpaca.now < datetime(2026, 10, 9, 20, tzinfo=timezone.utc)


@pytest.mark.parametrize("account", ["123456", "PA2"])
def test_keys_of_another_account_stop_the_watch_before_anything_is_sent(start, account):
    with pytest.raises(ValueError, match="paper account"):
        start(replay=False, account=account)


def test_a_second_run_on_the_same_account_stops_also_with_another_folder(start, left_open, tmp_path, monkeypatch):
    refused, real = [], left_open.answer

    def answer(method, path, params, body):
        if path == "/positions" and not refused:  # the first run is at work
            refused.append(None)
            try:
                run_cycle.paper(None, None, tmp_path / "other")
            except RuntimeError as exc:
                refused[0] = str(exc)
        return real(method, path, params, body)
    monkeypatch.setattr(left_open, "answer", answer)
    _, code, orders = start(alpaca=left_open, command=WATCH)
    assert refused[0] and "already running" in refused[0] and "PA1" not in refused[0]
    assert code == 0 and [len(o.legs) for o in orders] == [4, 4] and not any(left_open.held.values())
    assert run_cycle.paper(None, None, tmp_path / "other") is None  # the lock ended with the first run
    locks = [path.relative_to(tmp_path / "repo") for path in (tmp_path / "repo").rglob("*") if path.is_file()]
    assert len(locks) == 1 and locks[0].parts[0] == "state" and "PA1" not in str(locks[0])


def test_two_accounts_can_run_at_the_same_time(tmp_path, monkeypatch):
    monkeypatch.setattr(run_cycle, "ROOT", tmp_path)
    with run_cycle.only_one_run(run_cycle.account_folder("PA1")), run_cycle.only_one_run(run_cycle.account_folder("PA2")):
        pass


def test_a_lock_ends_with_a_process_that_is_killed(tmp_path):
    code = ("import os, sys, pathlib, run_cycle\n"
            "with run_cycle.only_one_run(pathlib.Path(sys.argv[1])): os._exit(9)")
    assert subprocess.run([sys.executable, "-c", code, str(tmp_path)], cwd=ROOT).returncode == 9
    with run_cycle.only_one_run(tmp_path):
        pass


WATCH = ("--broker", "paper")


def test_the_scripted_model_never_trades_on_the_paper_account(start, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(Alpaca, "answer", lambda *a: asked.append(a))
    with pytest.raises(SystemExit) as stop:
        start(command=(*WATCH, "--replay", str(ROOT / "fixtures" / "days" / "approved.json")))
    assert stop.value.code == 2 and "--model live" in capsys.readouterr().err
    assert asked == []


def test_watching_needs_no_model_and_with_nothing_saved_writes_no_report(start, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    _, code, _ = start(command=WATCH)
    assert code == 0 and capsys.readouterr().out == "Nothing is open any more.\n"
    assert not list(tmp_path.rglob("report-*.html"))


@pytest.fixture
def left_open(start):
    """The account after a first run that was stopped while its position is open."""
    day = json.loads((ROOT / "fixtures" / "days" / "approved.json").read_text(encoding="utf-8"))
    alpaca = Alpaca({q["symbol"]: (q["bid"], q["ask"]) for q in day["chain"]["quotes"]})
    alpaca.interrupted = True
    with pytest.raises(KeyboardInterrupt):
        start(alpaca=alpaca)
    assert any(alpaca.held.values())
    alpaca.interrupted = False
    return alpaca


def test_the_watch_writes_the_report_of_the_cycle_it_closed(start, left_open, tmp_path, capsys):
    alpaca = left_open
    _, code, orders = start(alpaca=alpaca, command=WATCH)
    report = tmp_path / "state" / f"report-{orders[0].cycle_id}.html"
    assert code == 0 and not any(alpaca.held.values())
    assert "<h3>Close (" in report.read_text(encoding="utf-8")
    assert f"Report: {report}" in capsys.readouterr().out


REFUSED = "Alpaca refused the keys; check ALPACA_API_KEY and ALPACA_API_SECRET_KEY in .env"


@pytest.mark.parametrize(("status", "text"), [
    (401, REFUSED), (403, REFUSED), (500, "Alpaca answered with error 500; try again later"),
])
def test_an_error_about_the_account_gives_one_short_line(start, monkeypatch, capsys, status, text):
    monkeypatch.setenv("ALPACA_API_KEY", "key-that-stays-hidden")
    monkeypatch.setenv("ALPACA_API_SECRET_KEY", "secret-that-stays-hidden")
    _, code, _ = start(command=WATCH, refuse=status)
    out, err = capsys.readouterr()
    assert code == 2 and err == f"Stopped: {text}\n"
    assert "stays-hidden" not in out + err


OFFLINE = "Alpaca could not be reached; check the internet connection"


def faults_at_start(monkeypatch, alpaca, *faults):
    """The first questions about the account fail like this. Returns the list of everything that is asked."""
    asked, waiting, real = [], list(faults), alpaca.answer

    def answer(method, path, params, body):
        asked.append((method, path))
        if path != "/account" or not waiting:
            return real(method, path, params, body)
        fault = waiting.pop(0)
        if isinstance(fault, Exception):
            raise fault
        return fault, {"code": fault * 100000, "message": "no"}
    monkeypatch.setattr(alpaca, "answer", answer)
    return asked


@pytest.mark.parametrize("fault", [requests.ConnectionError("a long technical text"), requests.ReadTimeout("also long")])
def test_a_lost_connection_at_the_start_gives_one_short_line(start, monkeypatch, capsys, fault):
    alpaca = Alpaca({})
    faults_at_start(monkeypatch, alpaca, fault)
    _, code, _ = start(alpaca=alpaca, command=WATCH)
    assert code == 2 and capsys.readouterr().err == f"Stopped: {OFFLINE}\n"


@pytest.mark.parametrize(("first", "second", "text"), [
    (requests.ConnectionError("long"), 500, OFFLINE),
    (500, requests.ConnectionError("long"), "Alpaca answered with error 500"),
])
def test_with_a_saved_order_a_fault_at_the_start_does_not_end_the_watch(
    start, left_open, monkeypatch, capsys, first, second, text
):
    asked = faults_at_start(monkeypatch, left_open, first, second, requests.ReadTimeout("long"))
    begin = left_open.now
    _, code, orders = start(alpaca=left_open, command=WATCH)
    assert code == 0 and not any(left_open.held.values()) and orders[-1].reason == "forced_close"
    assert asked[:4] == [("GET", "/account")] * 4 and asked[4][1] != "/account"  # nothing else before the check
    assert left_open.now - begin >= timedelta(seconds=3 * run_cycle.WATCH_EVERY_SECONDS)
    assert capsys.readouterr().err == (
        f"Waiting: {text}. A position may be open, so Alpaca is asked again every 30 seconds.\n")


def test_with_a_saved_order_refused_keys_and_a_wrong_account_still_stop(start, left_open, monkeypatch, capsys):
    before = len(left_open.sent)
    for account, refuse, text in (("PA1", 401, REFUSED), ("PA1", 403, REFUSED), ("PA2", None, "another paper account"),
                                  ("123456", None, "only a paper account is allowed")):
        left_open.account, left_open.refuse = account, refuse
        _, code, _ = start(alpaca=left_open, command=WATCH)
        err = capsys.readouterr().err
        assert code == 2 and err.startswith("Stopped: ") and text in err and err.count("\n") == 1
    assert len(left_open.sent) == before


def test_an_empty_account_figure_stops_the_new_trade_but_not_the_watch(start, left_open, monkeypatch, capsys):
    real = left_open.answer

    def answer(method, path, params, body):
        status, data = real(method, path, params, body)
        return status, data | {"options_buying_power": None} if path == "/account" else data
    monkeypatch.setattr(left_open, "answer", answer)
    _, outcome, orders = start(alpaca=left_open)  # with a day file, so it would open a trade
    assert outcome is None and not any(left_open.held.values())
    assert [(o.purpose, o.reason, o.status) for o in orders] == [("open", "", "filled"), ("close", "forced_close", "filled")]
    assert capsys.readouterr().err == (
        "No new trade: Alpaca gives no options_buying_power for this account; check that it may trade options. "
        "Open positions are still watched.\n")


@pytest.mark.parametrize("broken", ["old cycle", "no space"])
def test_one_report_that_fails_does_not_stop_the_others(start, left_open, tmp_path, monkeypatch, capsys, broken):
    store = SqliteCyclePersistence(tmp_path / "state" / "cycles.db")
    (opened,) = store.orders("PA1")
    store.save_order(opened.model_copy(update={
        "client_order_id": "older", "cycle_id": "older", "status": "canceled", "filled_qty": 0}))
    with store._db:
        store._db.execute("INSERT INTO cycles SELECT account_id, 'older', completed_at, state FROM cycles")
        if broken == "old cycle":
            store._db.execute("UPDATE cycles SET state = '{\"from\": \"an old version\"}' WHERE cycle_id = 'older'")
        # The broken one comes first.
        store._db.execute("UPDATE orders SET number = 0 WHERE client_order_id = 'older'")
    if broken == "no space":
        real = Path.write_text

        def write_text(path, *args, **kwargs):
            if path.name == "report-older.html":
                raise OSError(28, "No space left on device")
            return real(path, *args, **kwargs)
        monkeypatch.setattr(Path, "write_text", write_text)
    _, code, _ = start(alpaca=left_open, command=WATCH)
    out, err = capsys.readouterr()
    assert code == 0 and f"report-{opened.cycle_id}.html" in out and "older" not in out
    assert err.startswith("No report for cycle older: ") and err.count("\n") == 1 and len(err) < 100


def test_an_order_without_a_saved_cycle_gets_no_report(start, tmp_path, capsys):
    """The watch closes a position that nobody here opened. That order belongs to no cycle."""
    stray = "XSP261009C00610000"
    alpaca = Alpaca({stray: (0.30, 0.32)})
    alpaca.held[stray] = -1
    _, code, orders = start(alpaca=alpaca, command=WATCH)
    out, err = capsys.readouterr()
    assert [(o.cycle_id, o.status) for o in orders] == [("none", "filled")]
    lines = out.splitlines()
    assert (code, err, lines[-1]) == (0, "", "Nothing is open any more.")
    assert "Not opened by this program" in lines[0] and "Closing order (forced close): filled" in lines[1]
    alpaca.held.clear()
    alpaca.now += timedelta(minutes=1)
    start(alpaca=alpaca, command=WATCH)  # a later run does not repeat them
    assert capsys.readouterr().out == "Nothing is open any more.\n"
    assert not list(tmp_path.rglob("report-*.html"))


@contextmanager
def logging_of_the_command():
    """Without the handlers of pytest, the command sets up its own and writes to the screen."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    root.handlers[:] = []
    try:
        yield
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)


def between(monkeypatch, alpaca, begin, end, path, change):
    """Until `end`, the answers to `path` are changed."""
    real = alpaca.answer

    def answer(method, asked, params, body):
        status, data = real(method, asked, params, body)
        if asked == path and begin <= alpaca.now < end:
            change(data)
        return status, data
    monkeypatch.setattr(alpaca, "answer", answer)


@pytest.mark.parametrize(("path", "change", "why"), [
    ("/clock", lambda clock: clock.update(is_open=False), "Alpaca says that the market is closed"),
    ("/positions", lambda positions: positions[-1].update(current_price=None), "No price for XSP"),
])
def test_the_command_shows_a_forced_close_that_cannot_be_sent(start, left_open, monkeypatch, capsys, path, change, why):
    begin, end = datetime(2026, 10, 8, 19, tzinfo=timezone.utc), datetime(2026, 10, 9, 17, tzinfo=timezone.utc)
    between(monkeypatch, left_open, begin, end, path, change)
    with logging_of_the_command():
        _, code, orders = start(alpaca=left_open, command=WATCH)
    shown = [line for line in capsys.readouterr().err.splitlines() if "by hand in Alpaca" in line]
    assert len(shown) == 2 and all(line.startswith("ERROR") and why in line for line in shown)
    assert "8 October" in shown[0] and "9 October" in shown[1]
    assert code == 0 and orders[-1].reason == "forced_close" and not any(left_open.held.values())


def test_the_same_command_after_the_order_was_filled_does_not_say_it_was_not_sent(start, left_open, tmp_path, monkeypatch):
    evening = datetime(2026, 10, 6, 20, tzinfo=timezone.utc)
    between(monkeypatch, left_open, left_open.now, evening, "/clock", lambda clock: clock.update(is_open=False))
    _, outcome, orders = start(alpaca=left_open)
    events = SqliteCyclePersistence(tmp_path / "state" / "cycles.db").events("PA1", outcome.cycle.cycle_id)
    assert [o.purpose for o in orders] == ["open", "close"]
    assert not [e["text"] for e in events if "not sent" in e["text"]]
