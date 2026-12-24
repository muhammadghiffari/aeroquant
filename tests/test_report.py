"""One page that explains a cycle, made only from what was saved."""

import json
import re
from html.parser import HTMLParser

import pytest

import run_cycle
from evaluation.report import build_report
from evaluation.scripted_gateway import ScriptedGateway
from evaluation.store import SqliteCyclePersistence
from tests.test_run_cycle import DAYS, MODELS, ROOT


def report(folder, name, day=None):
    outcome = run_cycle.replay(day or DAYS / f"{name}.json", ScriptedGateway(MODELS / f"{name}.json"), folder)
    store = SqliteCyclePersistence(folder / "cycles.db")
    return build_report(store, run_cycle.SIM_ACCOUNT, outcome.cycle.cycle_id), outcome


class Text(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.parts, self.tags, self._skip = [], [], False
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        self._skip = tag == "style"

    def handle_endtag(self, tag):
        self._skip = False

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)

    @property
    def text(self):
        return re.sub(r"\s+", " ", " ".join(self.parts))


def test_an_approved_cycle_shows_everything(tmp_path):
    page, outcome = report(tmp_path, "approved")
    text = Text(page).text
    for check in outcome.cycle.risk_decision.checks:
        assert f"{check.name} {check.value} {check.limit} Pass" in text
    for words in (outcome.cycle.chief_report.rationale, outcome.cycle.bull_report.arguments[0], "Approved",
                  "generated", "600.00", "Closing order (take profit): filled", "$79.00", "No major events are planned."):
        assert words in text, words


@pytest.mark.parametrize(("name", "words"), [
    ("loss-limit", ["Rejected", "Result today -3.50% above -3.00% Fail", "No order was sent."]),
    ("wide-spread", ["Rejected", "at most 5.0% Fail"]),
    ("low-volatility", ["No trade", "Volatility is too low", "No model was asked", "No order was sent."]),
    ("old-data", ["No trade", "20 minutes old", "No order was sent."]),
])
def test_a_day_without_a_trade_says_why(tmp_path, name, words):
    text = Text(report(tmp_path, name)[0]).text
    for word in words:
        assert word in text, word


def test_the_page_needs_nothing_from_outside(tmp_path):
    page = report(tmp_path, "approved")[0]
    tags = Text(page).tags
    assert not [tag for tag, attrs in tags if tag in ("script", "link", "img", "iframe") or "src" in attrs]
    assert "http" not in page and "@import" not in page and "url(" not in page
    assert '<html lang="en">' in page and 'name="viewport"' in page


def test_text_from_outside_cannot_become_part_of_the_page(tmp_path):
    day = json.loads((DAYS / "approved.json").read_text(encoding="utf-8"))
    day["news"] = ["<script>alert(1)</script>"]
    path = tmp_path / "day.json"
    path.write_text(json.dumps(day), encoding="utf-8")
    page, _ = report(tmp_path / "run", "approved", path)
    assert "<script" not in page and "&lt;script&gt;" in page


def test_the_report_says_when_the_model_read_only_a_part_of_the_news(tmp_path):
    day = json.loads((DAYS / "approved.json").read_text(encoding="utf-8"))
    day["news"] = ["s" * 500, "l" * 501]
    path = tmp_path / "day.json"
    path.write_text(json.dumps(day), encoding="utf-8")
    text = Text(report(tmp_path / "run", "approved", path)[0]).text
    assert "l" * 501 + " (the model read only the first 500 characters)" in text
    assert text.count("the model read only") == 1


def test_two_runs_give_the_same_report(tmp_path):
    assert report(tmp_path / "one", "stop-loss")[0] == report(tmp_path / "two", "stop-loss")[0]


def test_the_sample_in_the_repo_is_up_to_date(tmp_path):
    assert (ROOT / "docs" / "sample-report.html").read_text(encoding="utf-8") == report(tmp_path, "approved")[0]
