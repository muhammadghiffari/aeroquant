# Audit aeroquant

- Date: 24 December 2026
- Commit: b1db207, branch `final/end-to-end`
- Every finding was checked in the code. "Tried" means that a small script outside the repo, or a changed copy of the repo, showed the effect.

**What this repo does:** A program looks at one market day, lets language models discuss one options trade, and lets plain Python code decide. If the trade is approved, it sends one limit order to a simulated broker or to an Alpaca paper account, then watches the position and closes it before expiry.

**Load assumed:** one person, one paper account, one run at a time, a few cycles a day, a watch that runs for days.

Some words: a *condor* is a trade with four options. Two are sold (they bring in money) and two are bought (they protect). A *leg* is one of the four. *Delta* says how likely an option is to end with a value: 0.16 is far from the price, 0.45 is close to it. A *stray* is a position at the broker that this program does not count as its own.

## Must fix

1. **A sold option without protection stays open for days** (`execution/monitor.py:L173-181` and `L293-299`)
   - **What this is:** When the broker's list does not fit a saved trade for 5 minutes, the monitor lets that trade go. What is left becomes a stray.
   - **Problem:** Strays are closed only in the last 25 hours. Tried: a put spread was open and the bought leg disappeared (closed by hand). The sold leg stayed open with no stop. Its price went to 9 times the start, and in 72 minutes no closing order was sent. The event "The position was changed outside this program" is not an error, so the screen shows nothing while the watch runs.
   - **Fix:** In `_close_strays`, buy back at once a sold leg that comes from a trade with the status `closed_elsewhere`, without the 25-hour wait. Log the change as an error. Add one test for it.
   - **If we skip it:** The rule "no naked options" is broken for up to 4 days, and nobody is told.
- **Status:** fixed (f7db6e5)

2. **The volatility rule can use an old number** (`data_engine/quant_engine.py:L356-420`, `data_engine/recorded.py:L31` and `L111`)
   - **What this is:** A trade is allowed only if volatility is high compared with the past year (rank and percentile of at least 60).
   - **Problem:** The rule takes the last row of the history as "now". That row may be up to 5 days old. The real value of now, `iv_atm`, is in the file but is not used here. Tried: volatility now 0.16, last row from yesterday 0.26. The day was approved. With the value of now the rank is about 29 and the percentile about 39, so it must be refused.
   - **Fix:** Use `iv_atm` as the current value in both functions, and compare it with the history. Add a test where the two differ.
   - **If we skip it:** The program sells cheap options one day after a jump. That is a trade on old data (rule 9).
- **Status:** fixed (8884846)

3. **The sold options can be much too close to the price** (`orchestrator/candidate_builder.py:L446-474`)
   - **What this is:** The builder should sell options with a delta of about 0.16.
   - **Problem:** It takes the nearest delta that has a partner, however far away that is. There is no limit. Tried: `approved.json` with only the strikes from 593 to 607. The program sold deltas of -0.43 and 0.45, and every risk check passed.
   - **Fix:** Skip a contract if its delta is too far from the target, for example more than 0.05. If none is left, the existing text "no pair of contracts fits the target delta" is then true. Write the number in `docs/DECISIONS.md`.
   - **If we skip it:** A chain with holes leads to a different and riskier trade. The largest loss is still limited, but a loss is much more likely.
- **Status:** fixed (8884846)

4. **The limit of 6 open positions does not work on the paper account** (`run_cycle.py:L189-190`)
   - **What this is:** The program counts open positions from the broker's list, for the rule "fewer than 6".
   - **Problem:** It counts each expiry and kind once. The comment says that this "can only be too high". That is wrong. Tried: 8 condors with one expiry are counted as 2.
   - **Fix:** Count sold contracts: add up the sold puts, add up the sold calls, and take the higher sum. With 1 contract for each trade this is exact. Add a test with three condors on one expiry.
   - **If we skip it:** Many trades can be open on one day. Only the 60% exposure rule still stops them.
- **Status:** fixed (8884846, 37803f5)

## Should fix

5. **Two runs with different folders can split one trade** (`run_cycle.py:L57-67` and `L205`)
   - **What this is:** A lock stops two runs at the same time, but only in the same state folder.
   - **Problem:** `--broker paper` and `--broker paper --state other` can run together on one account. The second run does not know the trade of the first one. Tried: at the time of the forced close the second run bought back the sold leg alone, and the bought leg stayed open.
   - **Fix:** For the paper account, also take a lock with the account number in its name, in the fixed folder `state/`. Reuse `only_one_run`.
   - **If we skip it:** A trade can be closed in pieces, not as one order.
- **Status:** fixed (9a0c692)

6. **The watch stands still while the models talk** (`run_cycle.py:L229-232`)
   - **What this is:** With a day file, the paper run looks at open positions once, then asks the models, then watches again.
   - **Problem:** One model call may wait 60 seconds, or 120 with the fallback. In the worst case the steps follow each other 7 times. That is 7 to 14 minutes without a stop for older positions. Read in the code, not tried. The quotes are too old after 5 minutes anyway, so a longer talk can never lead to a trade.
   - **Fix:** Give the whole debate one time limit of 5 minutes, checked before each model call. After it the cycle ends without a trade.
   - **If we skip it:** A stop loss on another position can come up to 14 minutes late.
- **Status:** fixed (9a0c692)

7. **The sixth news item is dropped without a word** (`orchestrator/nodes.py:L578`)
   - **What this is:** The news analyst can stop a trade when a big event is near.
   - **Problem:** Only the first 5 items go to the model. Tried: the sixth item was "FOMC decision tomorrow" and it was not in the question. The report still lists all items, as if the model had read them.
   - **Fix:** Refuse a file with more items than the limit, or send all of them up to a total length and write in the report how many were read.
   - **If we skip it:** A trade can open just before a big event, and the report hides why.
- **Status:** fixed (9a0c692)

8. **One month of history counts as a year** (`data_engine/quant_engine.py:L356-420`, `orchestrator/nodes.py:L348-351`)
   - **What this is:** The volatility rank should compare today with 252 trading days.
   - **Problem:** 31 rows are enough. The engine marks the result as `stale`, but no code reads that mark. Tried: `approved.json` with 31 rows of volatility was approved. The report then says "Its rank in the past year".
   - **Fix:** In `node_quant`, stop if `iv_rank_quality` is not `primary`. If the owner wants to allow a shorter history, show the number of days in the report.
   - **If we skip it:** The main entry rule can rest on one calm month.
- **Status:** fixed (9a0c692)

9. **The momentum number is calculated the wrong way** (`data_engine/quant_engine.py:L487-527`)
   - **What this is:** The technical manager gets a "Z-score", which says how unusual the move of the last 20 days is. Above 3 should be very rare.
   - **Problem:** The code compares a move of 20 days with the normal move of 1 day. Tried with 500 random price series: 48% were beyond 3. The two trend tests accept every value from -12 to 12, and the code cuts at 10, so they can never fail. Replacing the formula by the number 5 left all tests green.
   - **Fix:** Divide by the 1-day spread times the square root of 20, and subtract 20 times the daily mean of a longer window. Give the test one value worked out by hand. The sample report and the fixtures may have to be made again.
   - **If we skip it:** The model is told about strong trends that do not exist. No risk rule uses this number.
- **Status:** fixed (9a0c692)

10. **Three safety lines can break and no test notices** (`execution/broker.py:L255`, `run_cycle.py:L175-180`, `execution/monitor.py:L372-375`)
    - **What this is:** The buying power without borrowed money, the count of rejections in a row on the paper account, and the cap on the price of a forced close.
    - **Problem:** Tried in a copy: each line was broken, and its test files stayed green. The three changes were: no comparison with equity, a count that is always 0, and no cap of ten tries.
    - **Fix:** Three small tests: an account whose options buying power is higher than its equity; a second cycle on the same day after a rejection; a forced close with 12 tries.
    - **If we skip it:** A later change can switch off the stop after 5 rejections, or raise the largest allowed loss, without a red test.
- **Status:** fixed (9a0c692, 49759a8)

11. **The settings for profit and stop do nothing** (`agents/risk_manager.py:L486-487` and `L744-777`, `orchestrator/boundaries.py:L167-169`)
    - **What this is:** `RiskParams` has `tp_frac` and `sl_frac`. The order also carries two limits made from them.
    - **Problem:** The monitor never reads them. It uses its own 0.50 and 1.25 in `DefaultExitPolicy`. If somebody sets `sl_frac` to 1.0, every test and report looks fine and the stop stays at 1.25. `min_loss_pct` and `iv_rank_entry_threshold` in `RiskParams` are not read by any rule either.
    - **Fix:** Keep the numbers in `DefaultExitPolicy` only. Delete the four settings and the two order fields, and change the tests that name them. Old saved cycles still load, because `OrderIntent` ignores unknown fields.
    - **If we skip it:** The owner can believe that a stop was changed when it was not.
- **Status:** fixed (324cb49)

12. **Code that nothing uses** (several files)
    - **What this is:** Parts left from the first version. A search over the whole repo found no caller in the program.
    - **Problem:** They must be read and kept correct for nothing. The list: `DefaultCandidateBuilder` and `StubEvidenceGatherer` (`orchestrator/boundaries.py`); `_route_chief_repair` and `_route_risk_gate_decision` (`orchestrator/graph.py`); `next_phase`, `advance_repair_hop` and `to_thread_id` (`orchestrator/state.py`); `ForceCloseJob` and `get_claimed_legs` (`execution/force_close_guard.py`); `ATM_BAND` (`orchestrator/candidate_builder.py`); `_submitted_order_ids` (`execution/order_dispatcher.py`), which is written but never read, although its comment says that it prevents double orders. The real protection is the order ID at the broker, and that works.
    - **Fix:** Delete them, with their exports. Some have tests that only test them. `StubCyclePersistence` is used by tests only: move it to `tests/`.
    - **If we skip it:** Nothing breaks. A reader may trust a protection that is not there.
- **Status:** fixed (324cb49)

## Nice to have

13. **An account without options rights gives a long technical error** (`execution/broker.py:L255`)
    - **What this is:** At the start the program reads the account figures.
    - **Problem:** Alpaca's library allows an empty `options_buying_power`. Tried: an empty value gives a `TypeError`, and `main` does not catch that kind. The user sees a traceback.
    - **Fix:** If a figure is missing, raise `ValueError` with one short line, as for wrong keys.
    - **If we skip it:** Nothing is sent, but the user does not learn what is wrong.
- **Status:** fixed (49759a8)

14. **One library has a known security hole that this program does not reach** (`requirements.in`, `requirements.txt`)
    - **What this is:** `langgraph-checkpoint-sqlite` 3.1.1 saves the steps of a cycle.
    - **Problem:** GHSA-6hmw-9432-67qq (CVE-2026-115883, moderate) covers all versions before 3.1.2. The hole is in its *store* part. This program uses only the *saver* part, so there is no way in today. The other 65 pinned packages had no entry in the OSV database on this date.
    - **Fix:** Raise the pin to 3.1.2 and build `requirements.txt` again. The needed `langgraph-checkpoint` 4.3.0 or newer is already there.
    - **If we skip it:** No harm now. Security scanners will report it.
- **Status:** fixed (eff579d)

## For the owner

These are features or written decisions, not findings.

- `execution/scheduler.py` (365 lines) and `tests/test_scheduler.py` (296 lines): the command does not use them, and `docs/DECISIONS.md` says so. The monitor does the same job. Deleting them would also remove `reconcile()` from both brokers and two tests in `tests/test_sim_broker.py`.

## Result

`Verdict:` ~~Not ready for the paper account. Fix 1 to 4 first.~~ All 14 are fixed; the reasons and the chosen numbers are in `docs/DECISIONS.md`. No way to a double order was found within one state folder.

`Lean: about -150 lines, -0 dependencies possible.` With the scheduler, if the owner agrees: about -800 lines.

`Not checked:`
- The real Alpaca service and real models. Nothing was sent, and `.env` was not opened.
- The whole test suite in one run (8 GB of memory). Single test files were run in a copy.
- Whether Alpaca accepts XSP options, how late its list of positions is, and how it reports orders at the end of the day.
- The old documents in `docs/history/` and the two skills in `.claude/`: only searched, not read in full.
- Most tests were searched, not read line by line.
- The other branches. Docker: the repo has no Docker files.
