# Progress

Command for all checks: `python -m pytest -q` and `ruff check .`

| Task | State | Proof |
|---|---|---|
| 1 Clean start | done | `python -m pytest -q` → 237 passed (224 old + 13 new); `ruff check .` → no errors. CI has not run: the push address is off |
| 2 Evidence from files | done, except the check of the 5% limit with a real chain (`docs/HUMAN.md`) | `python -m pytest -q tests/test_recorded.py tests/test_exit_policy.py tests/test_risk_rules.py tests/test_market_time.py` → all pass; 7 days end with the expected decision and reason |
| 3 Simulated broker | done | `python -m pytest -q tests/test_sim_broker.py` → all pass, 10 tests run on both brokers. Never tried against the real Alpaca service |
| 4 Saving and restart | not started | |
| 5 The command | not started | |
| 6 Attacks | not started | |
| 7 Report | not started | |
| 8 Validator | not started | |
| 9 Release | not started | |

## Known faults, not fixed yet (Tasks 4 and 5)
- `execution/force_close_guard.py` sends a close at a made-up price of 0.01 if no price is known. It must send nothing and try again. `test_emergency_floor_price` must change with it.
- The same file adds 5% to the mark price for a sale too; it must subtract 5%.
- The ID of a forced close holds the time, so a restart could send it twice. It must stay the same for the same attempt.
- `execution/order_dispatcher.py` checks if an order has expired before it looks for it at the broker. After a crash and a late restart an accepted order would be missed. Look first.
- `_spread_aggregate_limit` rounds to 4 decimals; options need 2, never worse than the approved price.
- With 24 hours, the forced close starts at 16:00 New York time the day before expiry, when the market has just closed. Plan: 25 hours, and refuse new trades inside that time. In `tools/make_day.py`, the last step of `close-to-expiry` is at 16:30 and must be at 15:30.
- `win_rate_validator.py` mixes trading days and calendar days (Task 8).
- News text goes to the model without a mark that it is untrusted (Task 6).
- Model calls are made even if there is no candidate; that costs money for nothing.

## Plan for the next step
The graph ends with a saved decision and sends nothing. Task 4 adds `evaluation/store.py` (cycles, orders, events) and saves the order before it is sent. A monitor in `execution/`, without any model, then follows the order, takes profit, stops the loss and forces the close.
