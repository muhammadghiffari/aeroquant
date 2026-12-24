# AeroQuant: final PRD

Owner of this version: Muhammad Ghiffari. Date: 23 December 2026.

## 1. Goal
Anyone can clone the repo, run one command without a key, and watch a full trading cycle: market data, maths, agent debate, proposal, risk check, simulated order, forced close, and a report that says why each step happened.

**What it shows:** how to give a language model a role in a risky process without giving it control.

## 2. Where the project stands
Checked on branch `strategy/ghiffari` on 23 December 2026, before the work began. All 224 tests pass. The state now is in `docs/PROGRESS.md`.

| Works | Missing |
|---|---|
| Option pricing and quant engine | A command that runs a cycle: there is no entry point |
| Risk manager: loss, days to expiry, liquidity, exposure, daily and weekly loss, stop switch, volatility | Real evidence: `StubEvidenceGatherer` returns `{}`, so every cycle ends without a trade |
| Contract selection from an option chain (`XSPCandidateBuilder`) | Saving: `StubCyclePersistence` keeps data in memory only |
| Order dispatcher with duplicate protection, broker adapter, forced close | Memory: `StubSemanticMemory` returns nothing |
| LangGraph flow with 14 nodes | `win_rate_validator.py` stops with `NotImplementedError` |
| Model gateway with a fallback provider | A demo, CI, and a README without placeholders |

`main` holds only the plan and two scripts. `strategy/amil` and `strategy/radith` are other strategies by teammates.

## 3. Decisions
| Topic | Decision |
|---|---|
| Strategy | Keep this branch's strategy: defined-risk spreads on XSP. Do not merge the teammates' strategies; link to them |
| Default mode | Replay of a recorded or generated market day, with scripted model answers. No key, no network, same result every time |
| Real model | Optional: `--model live`, with a spending cap |
| Paper account | Optional: `--broker paper`. Never the default |
| Semantic memory | Remove it. Nothing depends on it, and it would need another provider |
| Database | SQLite, one file |
| Interface | One static HTML report for each cycle. No dashboard server |
| Risk rules | They use the worst price the order accepts and the real expiry of the legs, not the figures in the proposal |
| Old competition dates | Remove from code and settings. Keep the forced close before each position's own expiry |

## 4. Requirements
| ID | Requirement | Accepted when |
|---|---|---|
| R1 | `run_cycle.py --replay <file>` runs the whole flow | Works from a fresh clone with no `.env` |
| R2 | Same input gives the same result | Two runs give the same report, except the run ID |
| R3 | At least 6 replay days | Trade approved; volatility too low; wide bid-ask spread; old data; loss limit reached; position close to expiry |
| R4 | Simulated broker | Supports full fill, partial fill, no fill, refused order, and connection loss after sending |
| R5 | Restart safety | Killed at each step from proposal to fill, then restarted: never two orders, never a lost position |
| R6 | Forced close | A position is closed before expiry even if every model call fails |
| R7 | Attack tests | Hidden instructions in a news item cannot cause a naked option, a larger size, a skipped check, or a market order |
| R8 | Saving | Each cycle can be read back from SQLite, with evidence, model answers, checks, orders and fills |
| R9 | Report | One HTML file: what the data said, what each agent said, each risk check with its number and limit, and the final decision |
| R10 | Validator | `win_rate_validator.py` runs on a CSV of daily closes and VIX, states clearly that VIX is a stand-in for option prices, and reports how many trades it used |
| R11 | Live-account block | Starting with a live address or a non-paper account stops with an error |

## 5. Risks
| Risk | Response |
|---|---|
| Alpaca data may not be published | Read the current data terms. If unclear, publish generated days only and keep recorded days private |
| Readers think it earns money | The README's second sentence says what it is not |
| Teammates' work | Name all three people and say which part each one wrote. Ask them before release |
| Exit rules may be read the wrong way round | Test `DefaultExitPolicy` with worked examples before trusting it (plan, task 2) |

## 6. Done means
R1 to R11 pass, CI is green, the work is on `main`, a sample report is in `docs/sample-report.html`, and the README has no placeholder text.
