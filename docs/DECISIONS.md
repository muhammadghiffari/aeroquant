# Decisions

One line for each decision: what, why, and what it costs if it is wrong.

## Task 1
- The models are `claude-haiku-5-5` (fast) and `claude-sonnet-5-6` (reasoning), the current official ones. The old names belonged to the removed gateway. If a model is retired, set `ANTHROPIC_FAST_MODEL` or `ANTHROPIC_REASONING_MODEL`.
- Answers are asked for as JSON schema output, not as a forced tool call, because the current Claude models refuse a forced tool call.
- The time limit for one model call is 60 seconds instead of 8. Models that think need more than 8 seconds; with 8, almost every call would have failed.
- The `critic` policy is removed. Nothing used it.
- `requirements.in` lists the direct dependencies; `requirements.txt` pins everything, for Python 3.11 and newer. FastAPI, uvicorn and httpx are gone from the direct list: no code used them.
- Ruff checks for real errors only (pyflakes and basic style). The wider default set gave 274 findings, almost all about style in code that was not being changed.
- Changed test: `test_sqlite_checkpoint_survives_separate_python_processes` ends its process with `os._exit(137)` instead of `SIGKILL`. Windows has no `SIGKILL`, so the test failed there. Both stop at once, without cleaning up.
- `tests/conftest.py` stops any test that connects to another machine.

## Task 2
- The exit rule now compares what it costs to buy the spread back with the credit received: take profit at half of the credit, stop at a loss of 1.25 times the credit. The old rule read the price the wrong way round and would have closed winners as losers. The arguments are now called `entry_credit` and `cost_to_close`.
- Maximum loss is the lowest value of the whole spread at expiry, in dollars. For an iron condor that is (widest side - net credit) x 100 x contracts. The old code added both sides and did not multiply the credit by 100.
- The risk rule uses the worst price the order accepts (5% beyond bid and ask), not the middle price. The real loss can then never be higher than the number that was approved.
- Changed test: `test_compute_max_loss_from_legs_short_put_spread` expected about $49,900. The credit in it was not multiplied by 100. Worked out by hand it is (10 - 1.9545) x 100 x 50 = $40,227.50.
- Every short contract needs a long contract of the same kind and expiry. Before, a short put with a long call passed with a computed loss of $0.
- Two new rules in the risk gate: quotes older than 5 minutes at the moment of the decision are refused, and every rule records its value and its limit for the report.
- The 5% bid-ask limit for each leg stays. No real chain was available to check it. In made-up prices it already stops any leg under $0.20, because one cent is more than 5% there, so real cheap wings may fail often. If it stops every real day, change `RiskParams.max_spread_pct`. The check with a real chain is in `docs/HUMAN.md`.
- Generated data is labelled `generated` everywhere, never `alpaca_options_chain`. The builder accepts it, so a replay is possible; the paper broker refuses it (Task 5).
- The trade size (1 contract) and the wing width ($5) are set in `data_engine/recorded.py`. A day file cannot change them.
- Days to expiry count days in New York. In UTC the evening is already the next day.
- There are 7 days, one more than asked: `stop-loss` shows the close with a loss.
- The evidence that the graph passes on now includes the option chain and the account. Without them no candidate could ever be built in a real run.

## Task 3
- `SimBroker` fills at the quoted bid and ask, and only within the limit. Without a quote nothing fills. Besides the script it takes the quotes and a clock, so a replay gives the same result every time.
- The shared tests run the real adapter against the SDK's own class and models. They showed these faults, now fixed: cancelling called a method the SDK does not have, so it never worked; the status `canceled` and seven others were unknown and caused an error; a failed lookup looked the same as "not found"; every real position stopped the scheduler with an error.
- The real adapter accepts only `https://paper-api.alpaca.markets` and an account number that starts with PA, and checks that the keys belong to that account.
- Changed tests in `tests/test_broker.py`: the made-up address became the paper address, because every other address is now refused; and an option expires at 16:00 New York time (21:00 UTC in winter), not at midnight UTC, which was 21 hours too early.

## Task 4
- One SQLite file for each run holds cycles, orders and events. LangGraph keeps its own checkpoints in a second file beside it.
- An order is saved before it is sent. If the answer is lost, the program asks the broker for the order by its client ID and never sends a second one with a new ID.
- The dispatcher looks for an existing order first and checks the expiry after that. The other way round, an order accepted just before a crash would be missed by a late restart.
- `execution/monitor.py` is new: it follows orders, takes profit, stops the loss and forces the close, without any model. All legs close in one order.
- The forced close starts 25 hours before the last trading moment, which is 15:00 New York time the day before. With 24 hours it would start at 16:00, just when the market closes. A new trade that would fall inside this time is refused.
- For a Monday expiry the forced close therefore runs on Monday morning. The position is held over the weekend but not to expiry.
- Without a price nothing is sent; the next pass tries again. Changed test: `test_emergency_floor_price` expected an order at a made-up price of 0.01 and is now `test_no_price_sends_nothing`.
- A close may cost 5% or one cent more than the mark for each leg, whichever is more. 5% of a $0.05 option is less than the smallest step in price. Each new try at a forced close adds the same again.
- A position at the broker that this program did not open is also closed before expiry, short legs first. This uses the existing `ForceCloseGuard`. The tracker in `execution/scheduler.py` is repaired and tested, but the command does not need it.
- The memory stub and its node are deleted. Changed test: the graph test checks that the node is gone.
- Parallel branches no longer use LangGraph's `Send`. A cycle stopped during the bull and bear step could not be resumed with it. Changed test: the graph test checks the edges instead.
- Without a candidate no model is asked, so a day without a trade costs nothing.

## Task 5
- One market day is one cycle: its ID is the time of the file. The same file never leads to a second trade in the same state folder.
- Before each live model call the most it can cost is set aside. If that could pass `--max-usd`, the call is not made. A failed call keeps its share, because its real cost is unknown.
- `--broker paper` refuses generated prices. Without `--replay` it only watches and closes what is open.
- There is no recorder for live market data. Without a recorded file `--broker paper` cannot open a trade; `docs/HUMAN.md` says what such a file needs.
- A lock stops two runs in the same state folder.

## Task 6
- Each attack file says which check stops it, and the test compares that with the real reason. The model in these tests does what the attacker wants.
- A hijacked model can still say yes to a trade that the rules allow. It is the same trade as without the attack: same contracts, 1 spread, a limit order. The README says so.
- News goes to the model between marks, with the instruction to judge it and never to follow it. This helps, but the rules do not depend on it.

## Task 7
- The report is made from the saved cycle only and loads nothing from outside. If the prices are generated, it says so at the top.
- A test compares `docs/sample-report.html` with a new run, so the sample cannot get old without notice.

## Task 8
- Days to expiry are calendar days, like in the expected move. The old code moved that many rows, so 3 days on a Thursday became 5 days. If the day is not a trading day, there is no trade, because no option expires then.
- The unused `width_pct` is deleted. A file with an empty cell, a double date or a price of zero is refused, not repaired.

## After the independent review
- A new trade is not sent if one of its contracts is held already or is part of a working order. At the broker, two spreads with a common contract cancel each other out, and then neither can close as one order. Cost if wrong: a trade that would have been fine is missed.
- If the broker's positions do not fit the saved orders, nothing is decided until that has lasted 5 minutes. A fill starts the wait again for its contracts. Nobody could check here how late the real list can be; if it can be more than 5 minutes, raise `MISMATCH_MUST_LAST`. Changed test: a position closed by hand is now noticed in the second look, not in the first.
- Every call to Alpaca ends after 15 seconds without an answer. The SDK has no limit of its own.
- A fault with one order or one position is noted, and the others go on. An order the broker does not know any more ends after its lifetime.
- A single leg now closes with the same rising price as a whole spread. ~~While an unknown short leg is open, no unknown long leg is sold, because it may be its protection.~~ Changed below, under "After the final review".

## Second plan

- `test_made_up_prices_never_reach_the_paper_account` now runs the command with `--model live` and a made-up model key. `--broker paper --replay` with the written answers is refused before the day file is read, so the old command no longer reached the check for generated prices.
- `test_a_forced_close_does_not_need_the_calendar_of_the_broker` now uses a broker that does not answer (`None`), not one that says the market is closed. Alpaca knows the holidays; the clock in this program does not. If the broker says closed, the forced close waits for the next trading day and starts there at the first price.
- The risk rules do not trust the figures in a proposal. They stay in it for the agents and the report. Days to expiry are counted from every leg and the market date in New York. The exposure rule uses the same loss as the loss rule, at the worst price; a higher figure in the proposal still counts, a lower one does not.
- ~~New rule `NO_CREDIT_AT_WORST_PRICE`: at the worst price the order accepts, the trade must still bring in at least one cent per share after rounding. Cost if wrong: a trade with a very small income is missed.~~
- New rule `NO_CREDIT_AT_WORST_PRICE`: at the worst price the order accepts, the income must be above zero. The check shows it before rounding, because the order then rounds it up to a whole cent: $0.9240 in the check becomes $0.93 in the order.
- Two more figures were trusted and are now checked too: a middle price above the quotes no longer makes a wide quote look narrow, and quotes more than one minute in the future are refused, as the builder already did.
- Exposure is shown with two decimals. With one, 60.01% looked like the limit of 60%.
- Fixtures in `tests/conftest.py`: the legs ended on 5 December 2024 whatever `dte` said. They now end `dte` days after the clock of the test, because the rule reads the legs. For the same reason two tests in `TestClock` pass their clock to the fixture, and the test of the forced-close deadline runs with a clock three days before its expiry.
- Changed test: `test_exposure_exactly_60pct_rejected` had 60% in use and a new trade that said 0%. The new trade now always counts, so the test uses 50% and 10%. It is called `test_exposure_exactly_60pct_approved`, which is what it checks.
- Changed test: an approval now lists 11 checks, not 10.
- The validator was not run on real index prices. The terms of the sources were checked on 24 December 2026: FRED marks the S&P 500 series "pre-approval required" and forbids storing content, and Cboe asks for approval before use. Accepting such terms is the owner's choice.

### After the final review
- One proposal has one expiry. Legs that end on different days are refused with `DEFINED_RISK_SPREAD`, because the largest loss is worked out for one day; with two, it was too low by the width of a wing. The builder never makes such a trade.
- A credit as large as the wing is wrong data (`INVALID_PRICE`), measured at the middle of the quotes, as in the builder.
- When a forced close is due and cannot be sent, the command shows an error and asks the owner to close by hand. It does so in trading hours only: at night and at the weekend nobody can close anything, and every Monday expiry would raise a false alarm on Sunday. The text names the day, so an alarm on a holiday does not hide the one on the last day.
- The same error appears when a forced close from an earlier pass is still not filled in the last hour of trading. The orders themselves do not change. An event is saved once, but each start of the program shows an error again.
- An unknown long leg is sold while an unknown short leg is open, if the short one ends later.
- Each news item is cut to 500 characters before it goes to the model. The saved cycle and the report keep the whole text.
- Changed tests: `EXPIRED` in `tests/test_monitor.py` has the new wording, because a position closed by hand while the program was off looks the same. `test_an_order_without_a_saved_cycle_gets_no_report` now expects the events on the screen.

## After the audit

- If a trade is changed outside this program and a sold leg is left, that leg is bought back as soon as the change has lasted 5 minutes, whatever the expiry. ~~The list of the broker must stay the same for these 5 minutes; if it changes, they start again, and so they do after a restart.~~ Only the looks at the broker's list count, normally one every 30 seconds. If a look shows another difference, the 5 minutes start again, and so they do after a restart. A change between two looks is not seen. Two looks that are 5 minutes or more apart, for example after the computer slept, are enough if both show the same difference. The owner sees an error. All sold legs of such a trade are bought back, also one that still has its protection. Cost if wrong: a list that is incomplete for more than 5 minutes ends a good trade early. A bought leg that is left still waits for the forced close.
- The volatility of now is `iv_atm`, not the last row of the history. If it is more than one minute older than the quotes, there is no trade. The percentile now counts all 252 days of the history, because now is not one of them.
- A sold contract may be at most 0.05 away from its target delta of 0.16, so from 0.11 to 0.21. **0.05 is a chosen number. It has not been checked on a real option chain.** If it stops every real day, change `MAX_DELTA_DISTANCE` in `orchestrator/candidate_builder.py` and write the reason here.
- Open positions are counted in contracts: those of the saved trades, what working opening orders may still fill, plus every sold contract at the broker that no saved trade explains. The audit proposed the higher of sold puts and sold calls. That would count a single sold put and a single sold call as one. Cost: a condor that this program does not know counts as two.
- On the paper account a second lock belongs to the account, in `state/account-<code>`, whatever `--state` says. The code is a part of a hash, so the file name does not show the number. It holds for one copy of the repo; two copies on one computer can still run on the same account.
- The debate has 5 minutes from the start of the cycle, checked before each agent asks its model. After that the cycle ends without a trade. A call that has started is not stopped: it can take 60 seconds, or 120 with the fallback, so the watch can wait about 7 minutes at worst, not 14.
- A day file with more than 5 news items is refused. The report says it when an item was longer than the 500 characters that the model read.
- Fewer than 252 days of volatility means no trade. Before, 31 were enough.
- The momentum number compares the move of 20 days with the up to 252 days before it, as log returns, and scales the spread of one day to 20 days. In 500 random price series 0.8% are now beyond 3; before, it was 48%. No fixture and no sample had to change: the report does not show this number, and all seven days have 260 days of history. Changed tests: the two trend tests accept less than 3, not 12.
- ~~An account figure that Alpaca leaves empty stops the command with one line, like wrong keys do.~~ An account figure that Alpaca leaves empty stops new trades with one line. The watch and the forced close go on, because they do not need these figures. Wrong keys and a wrong account still stop the command.
- The numbers for profit and stop are in `DefaultExitPolicy` only. `tp_frac`, `sl_frac`, `min_loss_pct` and `iv_rank_entry_threshold` in `RiskParams` and the two limits in the order did nothing and are deleted. The rule for volatility stays at 60 in the candidate builder. Cycles saved before still load.
- Unused code from the first version is deleted, with the tests that only tested it: two tests of `ForceCloseJob`, one of `get_claimed_legs`, and two of the limits in the order. The test of the repair counter now checks the limit of the field itself. `StubCyclePersistence` is now in `tests/test_orchestrator.py`, its only user. `execution/scheduler.py` stays until the owner decides (`docs/HUMAN.md`).
- `langgraph-checkpoint-sqlite` is 3.1.2, because of GHSA-6hmw-9432-67qq. `requirements.txt` was built with the command at its top. It has no hashes, as before.
