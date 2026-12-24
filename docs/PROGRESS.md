# Progress

Command for all checks: `python -m pytest -q` and `ruff check .`

| Task | State | Proof |
|---|---|---|
| 1 Clean start | done | `python -m pytest -q` → 237 passed (224 old + 13 new); `ruff check .` → no errors. CI has not run: the push address is off |
| 2 Evidence from files | done, except the check of the 5% limit with a real chain (`docs/HUMAN.md`) | `python -m pytest -q tests/test_recorded.py tests/test_exit_policy.py tests/test_risk_rules.py tests/test_market_time.py` → all pass; 7 days end with the expected decision and reason |
| 3 Simulated broker | done | `python -m pytest -q tests/test_sim_broker.py` → all pass, 10 tests run on both brokers. Never tried against the real Alpaca service |
| 4 Saving and restart | done | `python -m pytest -q tests/test_store.py tests/test_restart.py tests/test_monitor.py tests/test_dispatch_saving.py` → all pass; stopped before and after every write and every call to the broker, and killed once as a real process |
| 5 The command | done with the simulated broker | `python run_cycle.py --replay fixtures/days/approved.json` → approved, opened, closed; `python -m pytest -q tests/test_run_cycle.py` → all pass. `--model live` and `--broker paper` were never run: no keys |
| 6 Attacks | done | `python -m pytest -q tests/test_attacks.py` → 10 passed; 6 attacks, no order reached the broker |
| 7 Report | done | `python -m pytest -q tests/test_report.py` → 9 passed; `docs/sample-report.html` looked at in Edge at 390 px (light) and 1440 px (dark), no sideways scrolling |
| 8 Validator | done, but never run on real prices | `python -m pytest -q tests/test_validator.py` → 11 passed, on small series with a known answer. The CSV with real closes and VIX has to come from the owner |
| 9 Release | done, except the optional paper run (no keys) | README without placeholders; old documents in `docs/history/` |
