"""The sentence corpus is well formed, and every sentence it records as passing still passes.

``tests/sentence_corpus/`` holds one YAML file per category of sentence, each
entry giving the facts its own words state. ``baseline.json`` lists the
entries that pass. A change may add to that list with
``python tools/sentence_score.py --write`` but may never remove from it.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

from story_examples import EXAMPLES  # noqa: E402


def _load_tool():
    spec = importlib.util.spec_from_file_location("sentence_score", ROOT / "tools" / "sentence_score.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


tool = _load_tool()


@pytest.fixture(scope="module")
def corpus():
    return tool.load_corpus()


@pytest.fixture(scope="module")
def results(corpus):
    return tool.score_corpus(corpus)


def test_corpus_is_well_formed(corpus):
    assert set(corpus) == set(tool.CATEGORIES)
    ids = [e["id"] for es in corpus.values() for e in es]
    assert len(ids) == len(set(ids))
    assert sum(map(len, corpus.values())) >= 400
    for category, entries in corpus.items():
        assert len(entries) >= tool.MINIMUM_ENTRIES[category], category
        for e in entries:
            assert set(e) <= tool.ENTRY_KEYS, e["id"]
            assert {"id", "sentence"} <= set(e), e
            assert e["id"].startswith(category + "-"), e["id"]
    sentences = [e["sentence"] for es in corpus.values() for e in es]
    assert len(sentences) == len(set(sentences))
    assert not set(sentences) & set(EXAMPLES)


@pytest.mark.parametrize("category", tool.CATEGORIES)
def test_category_keeps_its_passing_entries(category, results):
    passing = set(tool.read_baseline()[category]["passing"])
    lost = [r for r in results[category] if r.id in passing and not r.passed]
    if lost:
        pytest.fail("\n".join(f"{r.id}: {r.sentence!r}\n    " + "\n    ".join(r.failures) for r in lost),
                    pytrace=False)


def test_baseline_is_current(corpus, results):
    baseline = tool.read_baseline()
    stale = []
    for category, entries in results.items():
        recorded = baseline.get(category, {"total": None, "passing": []})
        if recorded["total"] != len(corpus[category]):
            stale.append(f"{category}: {len(corpus[category])} entries, baseline records {recorded['total']}")
        unrecorded = sorted(r.id for r in entries if r.passed and r.id not in set(recorded["passing"]))
        if unrecorded:
            stale.append(f"{category}: passing but not recorded: {', '.join(unrecorded)}")
    if stale:
        pytest.fail("run python tools/sentence_score.py --write\n" + "\n".join(stale), pytrace=False)


def test_score_entry_reports_each_failure():
    r = tool.score_entry({"id": "counts-x", "sentence": "A SaaS company with 500 users",
                          "counts": {"users": 400}, "refused": ["nothing"]})
    assert not r.passed and len(r.failures) == 2
    assert r.category == "counts"


def test_score_entry_passes_when_every_stated_fact_holds():
    r = tool.score_entry({"id": "rates-x", "sentence": "A SaaS company with 500 users and 12% churn",
                          "domain": "saas", "tables": ["users", "subscriptions"],
                          "counts": {"users": 500}, "rates": {"users.churned": 0.12}})
    assert r.passed, r.failures


def test_score_entry_reads_label_rates_and_labels():
    r = tool.score_entry({"id": "rates-y",
                          "sentence": "An ecommerce store with 1000 orders and 8% cancelled orders",
                          "rates": {"orders.status=cancelled": 0.08},
                          "labels": {"orders.status": ["completed", "shipped", "pending", "returned", "cancelled"]}})
    assert r.passed, r.failures


def test_score_entry_turns_an_exception_into_one_failure():
    r = tool.score_entry({"id": "windows-x", "sentence": "A SaaS company with 500 users",
                          "today": "not a date", "counts": {"users": 500}})
    assert not r.passed
    assert len(r.failures) == 1 and r.failures[0].split(":")[0].endswith("Error")
