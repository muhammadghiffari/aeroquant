"""Everything about a cycle can be read back from the file."""

from datetime import datetime, timedelta, timezone

from evaluation.store import OrderRecord, SqliteCyclePersistence
from orchestrator import CycleState
from tests.conftest import make_iron_condor_proposal
from agents.risk_manager import RiskManager

NOW = datetime(2026, 10, 6, 14, 30, tzinfo=timezone.utc)


def cycle(cycle_id="c1", account="PA-1", minutes=0, done=True):
    proposal = make_iron_condor_proposal()
    return CycleState(
        alpaca_account_id=account, cycle_id=cycle_id, started_at=NOW + timedelta(minutes=minutes),
        completed_at=NOW + timedelta(minutes=minutes) if done else None,
        evidence={"news": ["quiet"], "options_chain": {"contracts": {}}},
        risk_proposal=proposal, risk_decision=RiskManager().evaluate(proposal),
    )


def order(client_order_id="a", **changes):
    return OrderRecord(
        account_id="PA-1", client_order_id=client_order_id, cycle_id="c1", purpose="open", quantity=1,
        legs=[("XSP261009P00585000", "SELL", 1), ("XSP261009P00580000", "BUY", 1)],
        limit_price=-0.45, created_at=NOW, expires_at=NOW + timedelta(minutes=5), **changes,
    )


def test_a_cycle_comes_back_unchanged_after_a_new_start(tmp_path):
    saved = cycle()
    assert SqliteCyclePersistence(tmp_path / "a.db").save(saved) == (True, "")
    assert SqliteCyclePersistence(tmp_path / "a.db").load("PA-1", "c1") == saved


def test_cycles_of_another_account_stay_apart(tmp_path):
    store = SqliteCyclePersistence(tmp_path / "a.db")
    store.save(cycle(account="PA-1"))
    assert store.load("PA-2", "c1") is None and store.latest("PA-2") is None


def test_latest_is_the_last_finished_cycle(tmp_path):
    store = SqliteCyclePersistence(tmp_path / "a.db")
    for cycle_id, minutes, done in (("c2", 9, True), ("c1", 5, True), ("c3", 20, False)):
        store.save(cycle(cycle_id, minutes=minutes, done=done))
    assert store.latest("PA-1").cycle_id == "c2"


def test_a_failed_save_is_reported(tmp_path):
    store = SqliteCyclePersistence(tmp_path / "a.db")
    store._db.close()
    saved, error = store.save(cycle())
    assert saved is False and error


def test_orders_are_updated_in_place_and_keep_their_order(tmp_path):
    store = SqliteCyclePersistence(tmp_path / "a.db")
    store.save_order(order("b"))
    store.save_order(order("a"))
    store.save_order(order("b", status="filled", filled_qty=1, filled_price=-0.48))
    found = SqliteCyclePersistence(tmp_path / "a.db").orders("PA-1")
    assert [(o.client_order_id, o.status, o.filled_qty) for o in found] == [("b", "filled", 1), ("a", "saved", 0)]
    assert store.orders("PA-2") == []


def test_the_same_event_is_kept_once(tmp_path):
    store = SqliteCyclePersistence(tmp_path / "a.db")
    for _ in range(2):
        store.add_event("PA-1", "c1", NOW, "order", "sent")
    assert [(e["kind"], e["text"]) for e in store.events("PA-1", "c1")] == [("order", "sent")]
