"""The gateway talks to official addresses only, and needs no key to import."""

import subprocess
from types import SimpleNamespace
from pathlib import Path

import pytest
from pydantic import BaseModel

import model_gateway
from model_gateway import ModelGateway, check_base_url

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def keys(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("FEATHERLESS_API_KEY", "test-key")
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)


@pytest.mark.parametrize("url", ["https://api.anthropic.com", "https://api.featherless.ai/v1"])
def test_official_addresses_are_accepted(url):
    assert check_base_url(url) == url


@pytest.mark.parametrize("url", [
    "https://proxy.example.com/anthropic",
    "http://api.anthropic.com",
    "https://api.anthropic.com.example.com",
    "https://api.anthropic.com@example.com",
    "https://api.anthropic.com:8443",
    "",
])
def test_every_other_address_stops_with_an_error(url):
    with pytest.raises(ValueError, match="not an approved model address"):
        check_base_url(url)


def test_an_unapproved_address_in_the_environment_stops_the_gateway(keys, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://proxy.example.com/anthropic")
    with pytest.raises(ValueError, match="not an approved model address"):
        ModelGateway()


def test_official_models_come_first_in_every_policy(keys):
    chains = ModelGateway()._chains
    assert chains["fast_analysis"][0][0] == "claude-haiku-5-5"
    assert chains["strong_reasoning"][0][0] == "claude-sonnet-5-6"
    for chain in chains.values():
        assert chain[0][1].anthropic_api_url == "https://api.anthropic.com"


def test_the_fallback_is_left_out_without_its_key(keys, monkeypatch):
    monkeypatch.delenv("FEATHERLESS_API_KEY")
    assert [len(chain) for chain in ModelGateway()._chains.values()] == [1, 1]


def test_the_old_gateway_is_gone_from_code_and_settings():
    names = ("blue" + "pack", "byte" + "plus")
    files = subprocess.run(
        ["git", "ls-files", "*.py", ".env.example", "README.md", "docs/history"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout.split()
    assert files
    for file in files:
        text = (ROOT / file).read_text(encoding="utf-8").lower()
        assert not any(name in text for name in names), file


def test_importing_the_gateway_does_not_read_a_dotenv_file():
    assert not hasattr(model_gateway, "load_dotenv")


class Answer(BaseModel):
    text: str


class PaidClient:
    """Answers with a known number of tokens."""

    def __init__(self, tokens_in, tokens_out):
        self.calls, self.usage = 0, {"input_tokens": tokens_in, "output_tokens": tokens_out, "total_tokens": 0}

    def with_structured_output(self, *_, **__):
        return self

    def invoke(self, *_, **__):
        self.calls += 1
        return {"parsed": Answer(text="ok"), "raw": SimpleNamespace(usage_metadata=self.usage)}


def paid_gateway(max_usd, tokens_in=1_000, tokens_out=1_000):
    gateway, client = ModelGateway(max_usd=max_usd), PaidClient(tokens_in, tokens_out)
    gateway._chains = {"strong_reasoning": [("claude-sonnet-5-6", client)]}
    return gateway, client


def ask(gateway, text="hello"):
    return gateway.generate(role="chief", policy="strong_reasoning", messages=[{"role": "user", "content": text}],
                            response_model=Answer, correlation_id="c")


def test_the_cost_is_counted_from_the_tokens_used(keys):
    gateway, _ = paid_gateway(1.00)
    ask(gateway)
    assert gateway.spent_usd == pytest.approx(0.012)  # 1,000 x $2 + 1,000 x $10 for a million


def test_a_call_that_could_pass_the_limit_is_not_made(keys):
    # The longest answer alone can cost 8,000 x $10 for a million = $0.08.
    gateway, client = paid_gateway(0.09)
    ask(gateway)
    with pytest.raises(RuntimeError, match="spending limit"):
        ask(gateway)
    assert client.calls == 1


def test_a_long_question_counts_before_it_is_sent(keys):
    gateway, client = paid_gateway(0.09)
    with pytest.raises(RuntimeError, match="spending limit"):
        ask(gateway, "x" * 40_000)
    assert client.calls == 0


def test_a_model_without_a_known_price_stops_with_an_error(keys, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_FAST_MODEL", "claude-something-new")
    with pytest.raises(ValueError, match="price"):
        ModelGateway()


@pytest.mark.parametrize("limit", [float("nan"), float("inf"), -1.0])
def test_a_limit_that_is_not_a_real_amount_is_refused(keys, limit):
    with pytest.raises(ValueError, match="spending limit"):
        ModelGateway(max_usd=limit)


def test_a_limit_of_zero_refuses_every_call(keys):
    gateway, client = paid_gateway(0)
    with pytest.raises(RuntimeError, match="spending limit"):
        ask(gateway)
    assert client.calls == 0
