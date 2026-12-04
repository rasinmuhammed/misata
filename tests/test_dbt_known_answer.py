"""Answer keys for dbt models come from the schema's declarations, not from copied numbers."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest
from click.testing import CliRunner

from misata.cli import main
from misata.dbt.known_answer import KnownAnswerError, answer_key, declarations
from misata.yaml_schema import load_schema_file

ROOT = Path(__file__).resolve().parent.parent
RECIPE = ROOT / "examples" / "usecases" / "dbt-known-answer-tests"

RATES = """
name: churn
seed: 3
tables:
  accounts:
    rows: 2000
    columns:
      account_id: {type: int, unique: true}
      opened_at: {type: date, start: "2025-01-01", end: "2025-03-31"}
      churned: {type: boolean}
      fee: {type: float, min: 1, max: 100}
outcome_curves:
  - table: accounts
    column: fee
    time_column: opened_at
    value_mode: absolute
    start_date: "2025-01-01"
    curve_points:
      - {month: 1, target_value: 10000}
      - {month: 2, target_value: 12000}
      - {month: 3, target_value: 14000}
rate_curves:
  - table: accounts
    column: churned
    time_column: opened_at
    rate_points:
      - {period: "2025-01", rate: 0.1}
      - {period: "2025-02", rate: 0.2}
      - {period: "2025-03", rate: 0.25}
"""


@pytest.fixture
def recipe():
    return load_schema_file(RECIPE / "misata.yaml")


@pytest.fixture
def rates(tmp_path):
    path = tmp_path / "misata.yaml"
    path.write_text(RATES)
    return load_schema_file(path)


def test_declarations_are_named_by_the_column_they_write(recipe):
    names = {d.qualified for d in declarations(recipe)}
    assert names == {"outcome_curve:orders.amount", "group_shares:orders.channel"}


def test_an_outcome_curve_key_holds_the_declared_totals(recipe):
    key = answer_key(recipe, "orders.amount", model="fct_monthly_revenue", column="revenue")
    assert key.grain == "month" and key.period_column == "month"
    assert [(str(r.period), r.value) for r in key.rows] == [
        ("2025-01-01", 82000.0), ("2025-02-01", 88500.0), ("2025-03-01", 97250.0),
        ("2025-04-01", 101000.0), ("2025-05-01", 112400.0), ("2025-06-01", 125000.0)]
    assert all(r.tolerance == 0.005 for r in key.rows)


def test_a_coarser_grain_sums_whole_periods(recipe):
    key = answer_key(recipe, "orders.amount", model="m", column="revenue", grain="quarter")
    assert [(str(r.period), r.value) for r in key.rows] == [
        ("2025-01-01", 267750.0), ("2025-04-01", 338400.0)]


def test_a_grain_the_declaration_does_not_fill_is_refused(recipe):
    with pytest.raises(KnownAnswerError, match="only part of"):
        answer_key(recipe, "orders.amount", model="m", column="revenue", grain="year")
    with pytest.raises(KnownAnswerError, match="spans"):
        answer_key(recipe, "orders.amount", model="m", column="revenue", grain="week")


def test_a_group_share_key_splits_each_period(recipe):
    key = answer_key(recipe, "orders.channel", model="fct_monthly_revenue", column="revenue")
    assert key.group_column == "channel"
    january = {r.group: r.value for r in key.rows if str(r.period) == "2025-01-01"}
    assert january == {"web": 41000.0, "app": 28700.0, "marketplace": 12300.0}
    assert len(key.rows) == 18


def test_a_rate_key_is_held_to_the_nearest_row(rates):
    key = answer_key(rates, "accounts.churned", model="fct_churn", column="churn_rate")
    assert [r.value for r in key.rows] == [0.1, 0.2, 0.25]
    assert all(0 < r.tolerance <= 1 / 100 for r in key.rows)


def test_a_rate_without_row_counts_needs_a_tolerance(rates):
    rates.outcome_curves = []
    with pytest.raises(KnownAnswerError, match="--tolerance"):
        answer_key(rates, "accounts.churned", model="m", column="rate")
    key = answer_key(rates, "accounts.churned", model="m", column="rate", tolerance=0.01)
    assert {r.tolerance for r in key.rows} == {0.01}


def test_an_unknown_declaration_lists_the_ones_there_are(recipe):
    with pytest.raises(KnownAnswerError, match="outcome_curve:orders.amount"):
        answer_key(recipe, "orders.price", model="m", column="c")


def test_the_test_compares_the_model_to_the_seed(recipe):
    key = answer_key(recipe, "orders.amount", model="fct_monthly_revenue", column="revenue")
    sql = key.test_sql("known_revenue", "misata.yaml")
    assert "ref('known_revenue')" in sql and "ref('fct_monthly_revenue')" in sql
    assert "dbt.date_trunc('month', 'month')" in sql
    assert sql.startswith("-- Written by `misata dbt-known-answer`")
    csv = key.seed_csv()
    assert csv.splitlines()[0] == "month,revenue,tolerance"
    assert csv.splitlines()[1] == "2025-01-01,82000.00,0.005"


def _project(tmp_path: Path) -> Path:
    (tmp_path / "dbt_project.yml").write_text("name: shop\nprofile: shop\n")
    (tmp_path / "misata.yaml").write_text((RECIPE / "misata.yaml").read_text())
    return tmp_path


def _known(project: Path, *extra: str):
    return CliRunner().invoke(main, [
        "dbt-known-answer", "-c", str(project / "misata.yaml"), "--project-dir", str(project),
        "--declaration", "orders.amount", "--model", "fct_monthly_revenue",
        "--column", "revenue", *extra])


def test_the_command_writes_the_seed_and_the_test(tmp_path):
    project = _project(tmp_path)
    result = _known(project, "--json")
    envelope = json.loads(result.output)
    assert envelope["ok"], envelope
    seed = project / "seeds" / "known_fct_monthly_revenue_revenue.csv"
    test = project / "tests" / "assert_known_fct_monthly_revenue_revenue.sql"
    assert envelope["data"]["seed"] == str(seed) and envelope["data"]["test"] == str(test)
    assert pd.read_csv(seed)["revenue"].sum() == pytest.approx(606150.0)
    assert "known_fct_monthly_revenue_revenue" in test.read_text()


def test_regenerating_rewrites_its_own_files(tmp_path):
    project = _project(tmp_path)
    assert _known(project).exit_code == 0
    text = (project / "misata.yaml").read_text().replace("125000", "130000")
    (project / "misata.yaml").write_text(text)
    assert _known(project).exit_code == 0
    seed = pd.read_csv(project / "seeds" / "known_fct_monthly_revenue_revenue.csv")
    assert seed["revenue"].iloc[-1] == 130000.0


def test_a_file_misata_did_not_write_is_kept(tmp_path):
    project = _project(tmp_path)
    (project / "tests").mkdir()
    mine = project / "tests" / "assert_known_fct_monthly_revenue_revenue.sql"
    mine.write_text("select 1 where false")
    result = _known(project)
    assert result.exit_code != 0 and "--force" in result.output
    assert mine.read_text() == "select 1 where false"
    assert _known(project, "--force").exit_code == 0


# --------------------------------------------------------------------------- #
# The shipped examples carry keys the command writes, unedited
# --------------------------------------------------------------------------- #

SHIPPED = [
    (ROOT / "examples" / "dbt", "expected_mrr",
     dict(declaration="subscriptions.amount", model="monthly_mrr", column="total_mrr",
          period_column="subscription_month"), True),
    (RECIPE, "declared_revenue",
     dict(declaration="orders.amount", model="fct_monthly_revenue", column="revenue"), False),
    (RECIPE, "declared_channel_revenue",
     dict(declaration="orders.channel", model="fct_monthly_revenue", column="revenue"), False),
]


@pytest.mark.parametrize("project,name,args,seed_tracked", SHIPPED, ids=[s[1] for s in SHIPPED])
def test_shipped_answer_keys_are_what_the_command_writes(project, name, args, seed_tracked):
    schema = load_schema_file(project / "misata.yaml")
    key = answer_key(schema, **args)
    test = project / "tests" / f"assert_{name}.sql"
    assert test.read_text() == key.test_sql(name, "misata.yaml")
    if seed_tracked:
        assert (project / "seeds" / f"{name}.csv").read_text() == key.seed_csv()
