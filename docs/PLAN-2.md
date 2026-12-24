# AeroQuant Second Plan: the 11 small problems

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every problem in the list "Known small problems, not fixed" of `docs/PROGRESS.md` is fixed, each with a test that failed first.

**Architecture:** No new module. Each fix goes to the place all callers share: the model gateway, the broker adapter, the monitor, the risk rules.

**Tech Stack:** Python 3.12, Pydantic v2, alpaca-py, pytest, ruff.

**Spec:** `docs/PRD-final.md` and the list in `docs/PROGRESS.md`

## Global Constraints

- Every rule in `CLAUDE.md` applies: paper account only, limit orders only, no naked options, no position reaches expiry, no trade on missing data, no claim or hint of profit.
- The bid-ask limit for each leg stays at 5% (`max_spread_pct = 0.05`).
- Never touch, read out or quote the branch `strategy/radith`.
- Tests use no network and no key. All tests stay green; if an old test must change, write why in `docs/DECISIONS.md` under the heading `## Second plan`.
- A refused start prints one short line and gives exit code 2. A key never appears in a message.
- Ponytail rule: the smallest complete change. No new option, no new class unless a step names it.
- Checks: `.venv/Scripts/python -m pytest -q` and `.venv/Scripts/ruff check .`

## Review Focus

- The broker's clock does not answer during the last hour before the forced close: the close is still sent. (Task 2)
- A closing order is lost, but the position is still there: it is sent again with the same ID, as today. (Task 2)
- `--max-usd inf` or a negative number: refused like `nan`. (Task 1)
- `--broker paper` without `--replay` and without a model key: it still starts, because closing must never depend on a model. (Task 1)
- A holiday between today and the expiry: days to expiry count calendar days in New York, in the builder and in the risk rule alike. (Task 3)

---

### Task 1: The command and the paper account (problems 3, 4, 5, 8, 9)

**Files:**
- Modify: `model_gateway.py` (`ModelGateway.__init__`), `run_cycle.py` (`main`), `execution/broker.py` (`AlpacaConcreteBroker.__init__`, `get_account`), `README.md` if it names one of these behaviours
- Test: `tests/test_model_gateway.py`, `tests/test_run_cycle.py`, `tests/test_paper.py`, `tests/test_broker.py`

- [ ] **Step 1: Failing tests**
  - `ModelGateway(max_usd=x)` raises `ValueError` with "spending limit" for `nan`, `inf`, `-1`; `0` is allowed and refuses every call
  - the command `--replay fixtures/days/approved.json --broker paper` (scripted model) ends with code 2 and a text that names `--model live`; no request reaches the broker
  - the command `--broker paper` without `--replay` and without `ANTHROPIC_API_KEY` still watches
  - a broker built with `https://paper-api.alpaca.markets/` sends its requests to `https://paper-api.alpaca.markets/v2/...` with one slash
  - an Alpaca answer 401 and 403 on `/account`: the command prints `Stopped: Alpaca refused the keys; check ALPACA_API_KEY and ALPACA_API_SECRET_KEY in .env` and ends with code 2; an answer 500: `Stopped: Alpaca answered with error 500; try again later`; no output holds the key values
  - watch only, with a position from an earlier run: when the watch ends, `report-<cycle>.html` of that cycle exists and shows the closing order; with nothing ever saved no report is written and the text is still `Nothing is open any more.`
- [ ] **Step 2:** Run them → FAIL for the stated reason
- [ ] **Step 3: Implement.** The check of the limit stands first in `ModelGateway.__init__`. The refusal of the scripted model on the paper account is a `parser.error` in `main` beside the existing one. The adapter always keeps `PAPER_URL` itself, not the text it was given. `get_account` turns the SDK's `APIError` into `ValueError` (401, 403) or `RuntimeError` (other). After a paper run, `main` writes a report for every saved cycle of this account that has an order, plus the cycle of this run.
- [ ] **Step 4:** Focused tests, then the whole suite and ruff → PASS
- [ ] **Step 5:** Commit `fix: spending limit, paper account start and reports`

### Task 2: The watch (problems 1, 2, 7)

**Files:**
- Modify: `execution/monitor.py`, `execution/broker.py` (`is_market_open`), `execution/sim_broker.py`
- Test: `tests/test_monitor.py`, `tests/test_sim_broker.py`, `tests/test_broker.py`

**Interfaces:**
- `AlpacaBroker.is_market_open() -> bool | None`: `None` means that the broker did not answer. Every caller that opens a trade treats `None` as closed.

- [ ] **Step 1: Failing tests**
  - Problem 1: the opening is filled, the closing order was saved but never arrived, then the position is closed by hand. After `MISMATCH_MUST_LAST` the closing order is `not_sent`, the opening is `closed_elsewhere`, and `run_once()` returns `False`. The same for a leg that this program did not open (`stray-…`). If the position is still there, the close is sent again with the same client ID.
  - Problem 2: the program was off until after expiry and the broker no longer lists the position. The event says `The options expired on 9 October 2026 before this program closed them; the broker has the result` (with the real date) and not "changed outside this program". While the broker still lists an expired option, no order is sent for it.
  - `SimBroker`: an order that holds an expired option is refused with `refused: the option has expired`; an expired option is not in `get_positions()`.
  - Problem 7: the broker says closed (a holiday), the clock says Thursday 15:30 New York: a forced close sends nothing, and the first order after the holiday has the limit of the first try. The broker does not answer (`None`) at the same moment: the forced close is sent.
  - Opening with `None`: nothing is sent.
- [ ] **Step 2:** Run them → FAIL for the stated reason
- [ ] **Step 3: Implement** in the functions that exist. An option is expired from `option_details(symbol)[0]` on (its last trading moment). The simulated broker does not work out what an expired option was worth: `shortcut:` comment.
- [ ] **Step 4:** Focused tests, `tests/test_restart.py`, `tests/test_paper.py`, then the whole suite and ruff → PASS
- [ ] **Step 5:** Commit `fix: the watch ends, knows expiry and respects holidays`

### Task 3: The risk rules (problems 6, 10, 11) and the documents

**Files:**
- Modify: `agents/risk_manager.py`, `tests/conftest.py`, `docs/sample-report.html` (made by the program, not by hand), `docs/DECISIONS.md`, `docs/PROGRESS.md`, `docs/HUMAN.md`, `docs/PLAN.md`, `docs/PRD-final.md`, `docs/HASIL-SEMALAM.md`, `README.md` if it lists the rules
- Test: `tests/test_risk_rules.py`, `tests/test_risk_manager.py`

- [ ] **Step 1: Failing tests**
  - Problem 6: an iron condor whose middle price is an income, but whose worst accepted price (`_limit_price` of each leg) is a payment or zero, is rejected with the rule `NO_CREDIT_AT_WORST_PRICE`. A normal one passes, and the check shows the income in dollars per share.
  - Problem 10: the exposure rule counts the same loss as the loss rule (worst price) divided by the buying power. A trade that fits with the middle price but not with the worst price is rejected. A figure in the proposal that is higher still counts; a lower one does not.
  - Problem 11: the days to expiry come from the legs and the clock (`leg.expiration.date()` minus the market date in New York). A proposal that says 3 while its legs end today, tomorrow in UTC only, or in 40 days is rejected with the known rule names; legs with different expiries are held to both ends of the range.
- [ ] **Step 2:** Run them → FAIL for the stated reason
- [ ] **Step 3: Implement.** The figures in the proposal stay for the report of the agents; the rules do not trust them. Fixtures whose legs did not fit their own `dte` get legs that fit; write that in `docs/DECISIONS.md`.
- [ ] **Step 4:** Make the sample report again with the program. Whole suite and ruff → PASS. All 7 days in `fixtures/days` still end with the expected decision.
- [ ] **Step 5: Documents.** `docs/PROGRESS.md`: the 11 problems move to a table with the test that proves each fix. Decisions that no longer hold are struck with `~~...~~`, not deleted, and the new one stands below. `docs/HUMAN.md` in simple Indonesian, shortest task first, only what needs the owner's keys, eyes or GitHub account. Keep the warning about the branch `strategy/radith` without the address.
- [ ] **Step 6:** Commit `fix: risk rules use the worst price and the real expiry`
