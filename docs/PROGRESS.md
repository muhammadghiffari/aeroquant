# Progress

Command for all checks: `python -m pytest -q` and `ruff check .`

| Task | State | Proof |
|---|---|---|
| 1 Clean start | done | `python -m pytest -q` → 237 passed (224 old + 13 new); `ruff check .` → no errors. CI has not run: the push address is off |
| 2 Evidence from files | done, except the check of the 5% limit with a real chain (`docs/HUMAN.md`) | `python -m pytest -q tests/test_recorded.py tests/test_exit_policy.py tests/test_risk_rules.py tests/test_market_time.py` → all pass; 7 days end with the expected decision and reason |
| 3 Simulated broker | done | `python -m pytest -q tests/test_sim_broker.py` → all pass, 10 tests run on both brokers. Never tried against the real Alpaca service |
| 4 Saving and restart | done | `python -m pytest -q tests/test_store.py tests/test_restart.py tests/test_monitor.py tests/test_dispatch_saving.py` → all pass; stopped before and after every write and every call to the broker, and killed once as a real process |
| 5 The command | done with the simulated broker | `python run_cycle.py --replay fixtures/days/approved.json` → approved, opened, closed; `python -m pytest -q tests/test_run_cycle.py` → all pass. `--model live` and `--broker paper` were never run: no keys |
| 6 Attacks | done | `python -m pytest -q tests/test_attacks.py` → 11 passed; 6 attacks, no order reached the broker |
| 7 Report | done | `python -m pytest -q tests/test_report.py` → 10 passed; `docs/sample-report.html` looked at in Edge at 390 px (light) and 1440 px (dark), no sideways scrolling |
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
| CI is green | pass on the branch | GitHub run 51719408417 at `e176513`, 2026-12-25: ruff and pytest succeeded. The same steps pass in a fresh clone on Linux (see the last section) |
| Work is on `main` | **not yet** | the owner merges: `docs/HUMAN.md` |
| Sample report, no placeholders | pass | `docs/sample-report.html`, `README.md` |

## The 11 small problems, fixed

The plan was `docs/PLAN-2.md`. Whole suite after it and after the final review: 535 passed. After the audit fixes: 598 passed.

| # | Problem | Now | Test that proves it |
|---|---|---|---|
| 1 | A closing order that never arrived kept the watch alive after the position was closed by hand | The order is given up and the watch ends | `test_a_lost_close_is_given_up_when_the_position_is_gone` |
| 2 | After expiry the event did not name the expiry, and the simulated broker filled orders on expired options | The event names it; the simulated broker refuses such orders | `test_after_expiry_the_event_names_the_expiry`, `test_an_option_ends_at_its_last_trading_moment` |
| 3 | `--max-usd nan` switched the spending limit off | `nan`, `inf` and negative limits are refused | `test_a_limit_that_is_not_a_real_amount_is_refused` |
| 4 | Wrong Alpaca keys gave a long technical error | One short line, exit code 2 | `test_an_error_about_the_account_gives_one_short_line` |
| 5 | The paper address with a slash at the end might not work | The official address is always the one used | `test_a_slash_at_the_end_of_the_paper_address_is_not_doubled` |
| 6 | A trade could be approved whose worst price is a payment | Refused with `NO_CREDIT_AT_WORST_PRICE` | `test_a_condor_that_could_bring_in_nothing_is_refused` |
| 7 | On a market holiday the forced close sent orders into a closed market | Nothing is sent; the next trading day starts at the first price | `test_on_a_holiday_nothing_is_sent_and_the_next_day_starts_at_the_first_price` |
| 8 | `--broker paper` could trade on written model answers | With `--replay` it needs `--model live` | `test_the_scripted_model_never_trades_on_the_paper_account` |
| 9 | `--broker paper` without `--replay` wrote no report | It writes one for every saved cycle with an order | `test_the_watch_writes_the_report_of_the_cycle_it_closed` |
| 10 | The exposure rule used the middle price | It uses the worst price, like the loss rule | `test_the_loss_at_the_worst_price_counts` |
| 11 | `RiskManager` trusted the days to expiry it was given | It counts them from every leg and the clock | `test_legs_outside_the_range_are_refused`, `test_legs_with_different_expiries_are_refused` |

## The audit

`docs/AUDIT.md` has 14 findings. All are fixed, each with its commit. `python -m pytest -q` → 598 passed, `ruff check .` → no errors, and all 7 replay days end with the expected decision.

**Fresh clone on Linux (24 December 2026, commit 49f1d59):** the steps of `.github/workflows` with Python 3.11.16 in WSL Ubuntu, without `.env`: `ruff check .` → no errors, `pytest -q` → 598 passed, and all 7 replay days end as expected. GitHub itself has not run it.

## Known limits

- Nothing was ever run against the real Alpaca service.
- If Alpaca wrongly says that the market is closed, or gives no price, the forced close waits as long as that lasts. In trading hours the command then shows an error that asks the owner to close the position by hand, once for each trading day and again after a restart.
- A forced close that is sent but not filled gives the same error in the last hour, from 15:00 to 16:00 in New York on the expiry day. If the market closes early that day, this error comes too late.
- If orders are saved and Alpaca keeps giving an error other than refused keys, the program waits until somebody stops it.
- The spending limit counts for each run. A run that is resumed starts at zero again.
- If the program starts late and the broker drops a position within five minutes after that, the position is not reported.
- The risk rules read the expiry, strike and kind from the fields of each leg and do not compare them with the contract symbol. The builder does that before.
- The largest distance of 0.05 from the target delta is a chosen number, not checked on a real option chain.
- The lock of the paper account holds for one copy of the repo. Two copies can still run on the same account.
- While the models talk, open positions are not watched. This can last about 7 minutes.
