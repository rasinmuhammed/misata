"""The sentence corpus is well formed, and every sentence it records as passing still passes.

``tests/sentence_corpus/`` holds one YAML file per category of sentence, each
entry giving the facts its own words state. ``baseline.json`` lists the
entries that pass. A change may add to that list with
``python tools/sentence_score.py --write`` but may never remove from it.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

from story_examples import EXAMPLES  # noqa: E402


def _load_tool():
    # Imported by name, as the scorer's worker processes import it.
    if str(ROOT / "tools") not in sys.path:
        sys.path.append(str(ROOT / "tools"))
    return importlib.import_module("sentence_score")


tool = _load_tool()


@pytest.fixture(scope="module")
def corpus():
    return tool.load_corpus()


@pytest.fixture(scope="module")
def results(corpus):
    return tool.score_corpus(corpus, rows=True)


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
                          "counts": {"users": 400}, "refused": ["nothing"]}, rows=False)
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


# --- the rows check ----------------------------------------------------------

def _parsed(sentence, **options):
    from misata.story_parser import StoryParser

    parser = StoryParser()
    schema = parser.parse(sentence, default_rows=options.pop("rows", 1000), **options)
    return parser.interpretation(), schema


def test_rows_check_counts_rows_and_reads_labels_off_them():
    import pandas as pd

    parsed, schema = _parsed("An ecommerce store with 1000 orders and 8% cancelled orders", rows=200)
    entry = {"counts": {"orders": 1000},
             "labels": {"orders.status": ["completed", "shipped", "pending", "returned", "cancelled"]}}
    tables = {"orders": pd.DataFrame({"status": ["cancelled"] * 80 + ["refunded"] * 919})}
    failures = list(tool.rows_failures(entry, parsed, schema, tables))
    assert any("orders has 999 rows, expected 1000" in f for f in failures)
    assert any("orders.status holds 'refunded'" in f for f in failures)


def test_rows_check_measures_a_rate_exactly():
    import pandas as pd

    parsed, schema = _parsed("A SaaS company with 500 users and 12% churn")
    tables = {"users": pd.DataFrame({"churned": [True] * 61 + [False] * 439})}
    failures = list(tool.rows_failures({"rates": {"users.churned": 0.12}}, parsed, schema, tables))
    assert any("users.churned is true on 61 of 500 rows, expected 60" in f for f in failures)


def test_rows_check_counts_children_of_every_parent():
    import pandas as pd

    parsed, schema = _parsed("An ecommerce store with 3 customers, each with 2 to 4 orders")
    rel = next(r for r in schema.relationships if (r.parent_table, r.child_table) == ("customers", "orders"))
    tables = {"customers": pd.DataFrame({rel.parent_key: [1, 2, 3]}),
              "orders": pd.DataFrame({rel.child_key: [1, 1, 2, 2, 2, 2, 2]})}
    entry = {"relationships": [{"parent": "customers", "child": "orders", "min": 2, "max": 4}]}
    failures = list(tool.rows_failures(entry, parsed, schema, tables))
    assert any("customers -> orders: 0 to 5 per parent, expected 2 to 4" in f for f in failures)


def test_rows_check_finds_dates_outside_the_window():
    import pandas as pd

    parsed, schema = _parsed("An ecommerce store with 100 orders in 2023")
    column = next(c.name for c in schema.get_columns("orders") if c.type in ("date", "datetime"))
    tables = {name: pd.DataFrame() for name in (t.name for t in schema.tables)}
    tables["orders"] = pd.DataFrame({column: pd.to_datetime(["2023-03-01", "2024-01-01"])})
    entry = {"window": {"start": "2023-01-01", "end": "2023-12-31"}}
    failures = [f for f in tool.rows_failures(entry, parsed, schema, tables) if f.startswith("window")]
    assert failures == [f"window: orders.{column} runs 2023-03-01 to 2024-01-01, outside 2023-01-01..2023-12-31"]


def test_rows_check_fails_a_claim_the_rows_refute():
    import pandas as pd

    parsed, schema = _parsed("A SaaS company with 500 users and 12% churn")
    tables = {"users": pd.DataFrame({"churned": [True] * 70 + [False] * 430})}
    failures = list(tool.rows_failures({}, parsed, schema, tables))
    assert any(f.startswith("measured: '12% churn' does not hold") for f in failures)


def test_score_entry_generates_rows_with_every_seed():
    r = tool.score_entry({"id": "relationships-x",
                          "sentence": "An ecommerce store with 200 customers, each with 1 to 3 orders",
                          "relationships": [{"parent": "customers", "child": "orders", "min": 1, "max": 3}]},
                         rows=True)
    assert r.passed, r.failures
    assert r.measured == "rows"


def test_score_entry_reports_the_seed_whose_generation_fails(monkeypatch):
    import misata

    def refuse(schema, **_):
        raise RuntimeError(f"seed {schema.seed} refused")

    monkeypatch.setattr(misata, "generate_from_schema", refuse)
    r = tool.score_entry({"id": "counts-y", "sentence": "A SaaS company with 50 users"}, rows=True)
    assert not r.passed
    assert r.failures == tuple(f"rows (seed {s}): RuntimeError: seed {s} refused" for s in tool.SEEDS)


def test_entry_over_the_row_budget_is_measured_at_parse_level():
    r = tool.score_entry({"id": "numbers-x", "sentence": "A fintech with 1bn transactions",
                          "counts": {"transactions": 1_000_000_000}}, rows=True)
    assert r.passed, r.failures
    assert r.measured == "parse"


def test_parse_only_scoring_generates_nothing():
    r = tool.score_entry({"id": "counts-z", "sentence": "A SaaS company with 50 users"}, rows=False)
    assert r.passed and r.measured == "parse"


def test_rows_check_bounds_a_time_derived_from_a_birth_date_by_the_window_end_only():
    import pandas as pd

    parsed, schema = _parsed("An HR system with 4 employees and payroll in 2022")
    tables = {"employees": pd.DataFrame({"date_of_birth": pd.to_datetime(["1970-05-01"]),
                                         "hire_date": pd.to_datetime(["1995-03-01"])}),
              "payroll": pd.DataFrame({"period_start": pd.to_datetime(["2021-12-01"])})}
    entry = {"window": {"start": "2022-01-01", "end": "2022-12-31"}}
    failures = [f for f in tool.rows_failures(entry, parsed, schema, tables) if f.startswith("window")]
    assert failures == ["window: payroll.period_start runs 2021-12-01 to 2021-12-01, outside 2022-01-01..2022-12-31"]
