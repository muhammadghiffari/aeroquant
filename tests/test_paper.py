"""The paper account from start to end: the real SDK, with made-up answers in the form Alpaca uses."""

import json
import uuid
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

    def __init__(self, quotes, account="PA1", late=0):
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

    def run(replay=True, **options):
        alpaca = Alpaca({q["symbol"]: (q["bid"], q["ask"]) for q in day["chain"]["quotes"]}, **options)
        monkeypatch.setattr(requests.Session, "request", lambda *a, **k: alpaca.request(*a, **k))

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return alpaca.now
        monkeypatch.setattr(run_cycle, "datetime", Clock)

        def sleep(seconds):
            # Every 30 seconds for the first ten minutes, then in steps of an hour, for at most five days.
            minutes = (alpaca.now - datetime(2026, 10, 6, 14, 31, tzinfo=timezone.utc)) / timedelta(minutes=1)
            alpaca.now += timedelta(seconds=seconds) if minutes < 10 or alpaca.late else timedelta(hours=1)
            if alpaca.late and 10 < minutes < 60:
                alpaca.now = datetime(2026, 10, 8, 19, 5, tzinfo=timezone.utc)
            assert minutes < 5 * 24 * 60, "the watch does not end"
        monkeypatch.setattr(run_cycle.time, "sleep", sleep)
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
