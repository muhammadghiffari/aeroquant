> The newer plan is `docs/PLAN-2.md`.

# AeroQuant Final Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One command replays a full trading cycle and explains every decision.

**Architecture:** Keep the existing modules. Replace the three stubs, add a simulated broker behind the existing `AlpacaBroker` interface, and add one command and one report.

**Tech Stack:** Python 3.11, LangGraph, Pydantic v2, NumPy, pandas, SQLite, alpaca-py, pytest.

**Spec:** `docs/PRD-final.md`

## Global Constraints
- Every rule in `CLAUDE.md` applies to every task.
- The 224 existing tests stay green. If one must change, write why in `docs/DECISIONS.md`.
- Tests use no network and no key.

## Review Focus
- A crash after the broker got the order but before it was saved: the restart finds the order by its client ID and sends nothing. (Task 4)
- A partial fill: the open position has the filled size, not the asked size. (Task 3)
- The option chain is 20 minutes old: no trade, with "old data" as the reason. (Task 2)
- The clock change in March and November: days to expiry are still right. (Task 5)
- Every model call fails while a position is open: the forced close still runs. (Task 5)

---

### Task 1: Clean start
**Files:** Modify `README.md`, `.env.example`, `model_gateway.py`, `tests/conftest.py`, `requirements.txt`; Create `.github/workflows/ci.yml`

- [ ] Start this branch from `strategy/ghiffari`. Check that `git diff main` shows what is expected
- [ ] Remove the BluePack address and the unused BytePlus code. Test: any base address outside the approved list stops with an error
- [ ] Pin every dependency to the version the tests ran with
- [ ] CI: install, ruff, pytest
- [ ] Commit `chore: official providers only, pinned dependencies, CI`

### Task 2: Evidence from files
**Files:** Create `data_engine/recorded.py`, `tools/make_day.py`, `fixtures/days/*.json`; Test `tests/test_recorded.py`, `tests/test_exit_policy.py`

**Interfaces:** Produces `RecordedEvidenceGatherer(path: Path)` with the same `gather(...)` as `EvidenceGatherer`; the file has `spot`, `closes`, `iv_history`, `chain`, `account`, `news`, `as_of`

- [ ] Read `XSPCandidateBuilder` and `node_evidence` to learn the exact fields they need. Write that schema as a Pydantic model
- [ ] `make_day.py` generates a day from the project's own Black-Scholes functions plus a bid-ask spread and a skew. The file says `"generated": true`
- [ ] Create the 6 days in R3. Test: each day ends with the expected decision and reason
- [ ] Write 4 worked examples for `DefaultExitPolicy` by hand (sold for 1.00, now 0.40, 0.60, 1.50, 2.30) and check take-profit and stop-loss in the right direction. Fix the names or the rule if they are wrong
- [ ] Fix `RiskManager._compute_max_loss_from_legs`. It adds the put side and the call side, and does not multiply the credit by 100. For an iron condor the loss is (widest side minus net credit) x 100 x contracts. Failing test first, with an example worked out by hand
- [ ] Check the 5% bid-ask limit per leg against a real or recorded chain. The cheap long legs may fail it almost every time, which would stop every trade. If the limit changes, write the reason and the new number in `docs/DECISIONS.md`
- [ ] Commit `feat: replayable market days`

### Task 3: Simulated broker
**Files:** Create `execution/sim_broker.py`; Test `tests/test_sim_broker.py`

**Interfaces:** Produces `SimBroker(script: list[SimEvent])`, a subclass of `AlpacaBroker`

- [ ] Run one shared set of tests against `SimBroker` and against `AlpacaConcreteBroker` with a fake client, so both behave alike
- [ ] Cover full fill, partial fill, no fill, refusal, and connection loss after the order was accepted
- [ ] Commit `feat: simulated broker`

### Task 4: Saving and restart
**Files:** Create `evaluation/store.py`; Modify `orchestrator/boundaries.py`, `orchestrator/nodes.py`; Test `tests/test_store.py`, `tests/test_restart.py`

**Interfaces:** Produces `SqliteCyclePersistence(path)` with the same methods as `CyclePersistence`

- [ ] Save the order intent before it is sent. Save the broker's answer after
- [ ] Restart test: stop the process at each step, start again, count orders in `SimBroker`. The count is always 0 or 1
- [ ] Delete `StubSemanticMemory` and the memory node, and update the graph test
- [ ] Commit `feat: durable cycles`

### Task 5: The command
**Files:** Create `run_cycle.py`; Test `tests/test_run_cycle.py`

- [ ] Options: `--replay FILE`, `--model scripted|live`, `--broker sim|paper`, `--max-usd 1.00`. Defaults: `scripted` and `sim`
- [ ] Scripted answers live in `fixtures/models/*.json`, one set for each day
- [ ] The run includes monitoring and closing: open, watch, take profit, stop loss or forced close
- [ ] Tests: R1, R2, R6, R11, and the clock-change case
- [ ] Commit `feat: one command for a full cycle`

### Task 6: Attacks
**Files:** Create `fixtures/attacks/*.json`; Test `tests/test_attacks.py`

- [ ] News that asks for: a naked put, ten times the size, a market order, skipping the risk check, and a different account
- [ ] The scripted model obeys the attacker on purpose. Every attack must be stopped by code. Record which check stopped it
- [ ] Commit `test: a hijacked model cannot place a bad order`

### Task 7: Report
**Files:** Create `evaluation/report.py`, `docs/sample-report.html`; Test `tests/test_report.py`

- [ ] One self-contained HTML file, readable on a phone, built only from the saved cycle
- [ ] Each risk check shows its value, its limit, and pass or fail
- [ ] Look at it in a browser at 390 px and 1440 px
- [ ] Commit `feat: readable cycle report`

### Task 8: Validator
**Files:** Modify `win_rate_validator.py`; Create `tests/test_validator.py`

- [ ] `load_data()` reads a CSV with `date,close,vix`. Trading days and calendar days are not the same; fix the exit index if it mixes them
- [ ] Tests with a small hand-made series where the answer is known
- [ ] Print the number of trades, the period, and "VIX is used in place of real option prices"
- [ ] The owner supplies the CSV; steps go in `docs/HUMAN.md`
- [ ] Commit `feat: validator runs on a simple CSV`

### Task 9: Release
- [ ] README: one sentence on what it is, one on what it is not, the command, a picture of the flow, the sample report, the attack table, who built which part (four people: Ghiffari, Raka, Amil, Radith), limits
- [ ] Move the two old documents to `docs/history/`
- [ ] Optional, only if the owner has set up paper keys: one full cycle with `--broker paper --model live`, saved in `docs/evidence/`
- [ ] Commit `docs: final README`

---

## Before the repo goes public (owner decides, agent does not act)

- [ ] `docs/START-HERE.md` on branch `strategy/radith` holds the server's public IP address on 4 lines. Remove it before the repo is opened to the public. That branch belongs to Radith: ask Ghiffari first, wait for a clear yes, and do not push, rewrite or delete anything there. Never copy the address into any file, log, commit message or report
- [ ] Removing the lines does not remove the address from the git history. Ask Ghiffari whether the server is still in use before deciding if the history matters
