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
