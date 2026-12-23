# Progress

Command for all checks: `python -m pytest -q` and `ruff check .`

| Task | State | Proof |
|---|---|---|
| 1 Clean start | done | `python -m pytest -q` → 237 passed (224 old + 13 new); `ruff check .` → no errors. CI has not run: the push address is off |
| 2 Evidence from files | done, except the check of the 5% limit with a real chain (`docs/HUMAN.md`) | `python -m pytest -q tests/test_recorded.py tests/test_exit_policy.py tests/test_risk_rules.py tests/test_market_time.py` → all pass; 7 days end with the expected decision and reason |
