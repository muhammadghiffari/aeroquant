"""
Cycles, orders and events in one SQLite file. Every row carries the account.

An order is saved before it is sent, and again with the broker's answer. If the program
stops in between, the next start finds the saved order and asks the broker about it.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from orchestrator.boundaries import CyclePersistence
from orchestrator.state import CycleState


class OrderRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: str
    client_order_id: str
    cycle_id: str
    purpose: Literal["open", "close"]
    parent: str = ""  # for a close: the client ID of the order that opened the position
    reason: str = ""  # for a close: take_profit, stop_loss or forced_close
    quantity: int
    legs: list[tuple[str, Literal["BUY", "SELL"], int]]  # symbol, side, contracts for one spread
    limit_price: float  # for one spread; negative = the least to receive
    created_at: datetime
    expires_at: datetime
    broker_order_id: str | None = None
    # "saved" (the broker has not confirmed it), "not_sent", or the broker's own status
    status: str = "saved"
    filled_qty: int = 0
    filled_price: float | None = None


class SqliteCyclePersistence(CyclePersistence):
    def __init__(self, path: str | Path) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        # The graph may save from another thread. SQLite takes care of the locking.
        self._db = sqlite3.connect(path, check_same_thread=False)
        with self._db:
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS cycles (
                    account_id TEXT, cycle_id TEXT, completed_at TEXT, state TEXT NOT NULL,
                    PRIMARY KEY (account_id, cycle_id));
                CREATE TABLE IF NOT EXISTS orders (
                    number INTEGER PRIMARY KEY, account_id TEXT, client_order_id TEXT, record TEXT NOT NULL,
                    UNIQUE (account_id, client_order_id));
                CREATE TABLE IF NOT EXISTS events (
                    number INTEGER PRIMARY KEY, account_id TEXT, cycle_id TEXT, at TEXT, kind TEXT, text TEXT,
                    UNIQUE (account_id, cycle_id, at, kind, text));
            """)

    def save(self, cycle_state: CycleState) -> tuple[bool, str]:
        done = cycle_state.completed_at.isoformat() if cycle_state.completed_at else None
        try:
            with self._db:
                self._db.execute(
                    "INSERT OR REPLACE INTO cycles VALUES (?, ?, ?, ?)",
                    (cycle_state.alpaca_account_id, cycle_state.cycle_id, done, cycle_state.model_dump_json()),
                )
        except sqlite3.Error as exc:
            return False, str(exc)
        return True, ""

    def load(self, alpaca_account_id: str, cycle_id: str) -> CycleState | None:
        return self._one("cycle_id = ?", alpaca_account_id, cycle_id)

    def latest(self, alpaca_account_id: str) -> CycleState | None:
        return self._one("completed_at IS NOT NULL ORDER BY completed_at DESC LIMIT 1", alpaca_account_id)

    def _one(self, where: str, *values: str) -> CycleState | None:
        row = self._db.execute(f"SELECT state FROM cycles WHERE account_id = ? AND {where}", values).fetchone()
        return CycleState.model_validate_json(row[0]) if row else None

    def save_order(self, order: OrderRecord) -> None:
        with self._db:
            self._db.execute(
                "INSERT INTO orders (account_id, client_order_id, record) VALUES (?, ?, ?) "
                "ON CONFLICT (account_id, client_order_id) DO UPDATE SET record = excluded.record",
                (order.account_id, order.client_order_id, order.model_dump_json()),
            )

    def orders(self, account_id: str) -> list[OrderRecord]:
        rows = self._db.execute("SELECT record FROM orders WHERE account_id = ? ORDER BY number", (account_id,))
        return [OrderRecord.model_validate_json(record) for (record,) in rows]

    def add_event(self, account_id: str, cycle_id: str, at: datetime, kind: str, text: str) -> None:
        with self._db:
            self._db.execute(
                "INSERT OR IGNORE INTO events (account_id, cycle_id, at, kind, text) VALUES (?, ?, ?, ?, ?)",
                (account_id, cycle_id, at.isoformat(), kind, text),
            )

    def events(self, account_id: str, cycle_id: str) -> list[dict]:
        rows = self._db.execute(
            "SELECT at, kind, text FROM events WHERE account_id = ? AND cycle_id = ? ORDER BY number",
            (account_id, cycle_id),
        )
        return [{"at": datetime.fromisoformat(at), "kind": kind, "text": text} for at, kind, text in rows]
