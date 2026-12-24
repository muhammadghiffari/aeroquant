# AeroQuant: agent instructions

AeroQuant is an options trading agent for **paper trading only**. Language models may propose a trade. Plain Python code decides whether it may go out. It started as a team hackathon project (August to September 2026) and is now being finished as a safety project, not as a way to make money.

Read `docs/PRD-final.md`, then `docs/PLAN.md`. The old `AeroQuant-VRP-Harvester-PRD-2_6.md` and `RUNBOOK-2_6.md` are in `docs/history/`. Where they differ, `docs/PRD-final.md` wins.

## Rules that must hold
1. No agent node ever gets a trading tool. Only `execution/` talks to the broker, and only with an approved `OrderIntent`.
2. Every position has a defined maximum loss. No naked options. Multi-leg trades go out as one `MLEG` order.
3. Limit orders only.
4. No position may reach expiry. The forced close runs on its own and does not ask an agent.
5. Paper account only. The program must refuse to start with a live account or a live address.
6. Model access uses official addresses only: Anthropic or Featherless. The gateway `ai.bluepack.my.id` is no longer approved. Remove it from code, docs and `.env.example`.
7. All stored data carries `alpaca_account_id`. The LangGraph thread is `account:cycle`.
8. An accepted order is not a position. Only a fill confirmed by the broker counts, for opening and for closing. A restart must never send an order twice.
9. If data is missing, old or not finite, there is no trade. Never fill a gap with a made-up price.
10. No claim or hint of profit in code, docs or demo.

## Layout
`data_engine/` market data and maths · `agents/` risk manager · `orchestrator/` LangGraph flow · `execution/` orders, broker, forced close · `evaluation/` saving and reports · `model_gateway.py` the only way to call a model · `run_cycle.py` the command people use

## Commands
```bash
python -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
pytest -q
python run_cycle.py --replay fixtures/days/<day>.json
```

## Style
Python 3.11+. Pydantic models between modules. UTC in storage, `zoneinfo` for New York time. No network in tests. Failing test first. Prefer deleting code to adding it.
