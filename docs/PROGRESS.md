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
| Independent review | done | A reviewer that did not write the code found no critical and 6 important problems. All were reproduced with a test that failed first, or by removing the safety check, and then fixed. The 10 checks that could be removed without a failing test are now all noticed |

## Finish line of the PRD

| ID | Result | Proof |
|---|---|---|
| R1 One command | pass | fresh clone without `.env`: `python run_cycle.py --replay fixtures/days/approved.json` |
| R2 Same result twice | pass | `test_the_same_day_gives_the_same_result_twice` |
| R3 Six replay days | pass, there are 7 | `test_every_day_runs_from_data_to_a_closed_position` |
| R4 Simulated broker | pass | `tests/test_sim_broker.py` |
| R5 Restart | pass | `tests/test_restart.py`, with one real killed process |
| R6 Forced close | pass | `test_a_position_is_closed_before_expiry_even_if_every_model_call_fails`, `tests/test_monitor.py` |
| R7 Attacks | pass | `tests/test_attacks.py` |
| R8 Saving | pass | `tests/test_store.py` |
| R9 Report | pass | `tests/test_report.py`, `docs/sample-report.html` |
| R10 Validator | pass on small test series | `tests/test_validator.py`; never run on real prices |
| R11 Live-account block | pass | `test_a_live_address_or_account_stops_the_command`, `tests/test_paper.py` |
| CI is green | **not shown** | nothing was pushed |
| Work is on `main` | **not yet** | the owner merges: `docs/HUMAN.md` |
| Sample report, no placeholders | pass | `docs/sample-report.html`, `README.md` |

## Known small problems, not fixed

1. If a closing order never arrived and the position is then closed by hand, the watch does not end by itself.
2. If the program was off until after expiry, it says "changed outside this program" and does not name the expiry. The simulated broker still fills orders on expired options.
3. `--max-usd nan` switches the spending limit off.
4. Wrong Alpaca keys give a long technical error in place of a short message.
5. The paper address with a slash at the end is accepted but may not work.
6. With very wide prices, a trade could be approved whose worst price is a payment and not an income. Its largest loss is still counted right.
7. On a market holiday the forced close sends orders into a closed market, so the next morning starts at a wide limit.
8. `--broker paper` with the default scripted model can send a trade if the file is named like one of the sample files.
9. `--broker paper` without `--replay` saves everything but writes no HTML report.
10. The exposure rule uses the middle price; the loss rule uses the worst price.
11. `RiskManager` alone trusts the days to expiry it is given. The builder checks them first.
