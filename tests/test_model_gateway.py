"""The gateway talks to official addresses only, and needs no key to import."""

import subprocess
from pathlib import Path

import pytest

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
