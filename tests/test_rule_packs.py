"""Every shipped rule pack: fixtures hold and break by their pinned counts."""

import datetime as dt
import json
import re
import time
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from misata.rules import RuleError, builtin_packs, get_rule, loader
from misata.rules.evaluate import (
    connect_frames,
    evaluate_rule,
    run_fixture,
    validate_pack,
)
from misata.rules.render import render
from misata.schema import RuleBinding

NEGATIVE_COUNTS = {
    "physical.non_negative@1": 2, "physical.kelvin_positive@1": 1,
    "physical.running_draws_power@1": 2, "physical.no_negative_zero@1": 1,
    "accounting.journal_balanced@1": 1, "accounting.trial_balance_zero@1": 1,
    "accounting.opening_equals_prior_closing@1": 2, "accounting.statement_totals_match@1": 2,
    "accounting.first_statement_opening@1": 1,
}
ALL_RULES = [r for p in builtin_packs().values() for r in p.rules]


@pytest.mark.parametrize("rule", ALL_RULES, ids=lambda r: r.key)
def test_positive_fixture_holds(rule):
    out = run_fixture(rule, "positive")
    assert out.status == "passed" and out.exercised > 0


@pytest.mark.parametrize("rule", ALL_RULES, ids=lambda r: r.key)
def test_negative_fixture_fails_by_its_count(rule):
    out = run_fixture(rule, "negative")
    assert out.status == "failed"
    assert out.violations == rule.fixtures["negative"].violations
    assert out.examples, "a failing rule shows the rows that break it"


def test_negative_counts_are_pinned():
    assert {r.key: r.fixtures["negative"].violations for r in ALL_RULES} == NEGATIVE_COUNTS


def test_every_shipped_pack_validates():
    assert {name: validate_pack(p) for name, p in builtin_packs().items()} == \
        {name: [] for name in builtin_packs()}


@pytest.mark.parametrize("rule", ALL_RULES, ids=lambda r: r.key)
def test_every_rule_is_described_for_people_and_suggestions(rule):
    assert rule.title and rule.statement.strip().endswith(".")
    for name, spec in rule.roles.items():
        if spec.kind != "join":
            assert spec.hints, f"role {name} has no hints"


def test_rules_without_enforcement_are_the_documented_ones():
    unenforced = {r.id for r in ALL_RULES if not r.enforce}
    assert unenforced == {"physical.running_draws_power", "physical.no_negative_zero"}


@pytest.mark.parametrize("path", sorted(loader.PACKS_DIR.glob("*.yaml")), ids=lambda p: p.stem)
def test_shipped_pack_files_validate_against_the_json_schema(path):
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((Path(loader.__file__).parents[1] / "_schemas" /
                         "rule-pack.schema.json").read_text())
    data = yaml.safe_load(path.read_text())
    assert list(jsonschema.Draft202012Validator(schema).iter_errors(data)) == []


# Domain edge cases: each rule says exactly what its statement says on data
# shaped the way real tables are, not only on its fixtures.

def _evaluate(rule_id, roles, tables=None, params=None, con=None):
    binding = RuleBinding(rule=rule_id, roles=roles, params=params or {})
    return evaluate_rule(con if con is not None else connect_frames(tables), get_rule(rule_id),
                         binding)


def _duckdb(sql):
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect(":memory:")
    con.execute(sql)
    return con


LEDGER_ROLES = {"lines": "j", "entry": "entry_id", "debit": "debit", "credit": "credit"}


def _large_balanced_ledger(entries=500_000):
    """Entries of up to 10 million with each credit split in two, lines shuffled.

    Summed as doubles, these lines drift by more than a cent though every
    entry balances to the cent.
    """
    rng = np.random.default_rng(7)
    amount = rng.integers(1, 10**9, size=entries) / 100
    part = np.round(amount * rng.random(entries), 2)
    rest = np.round(amount - part, 2)
    blank = np.full(entries, np.nan)
    frame = pd.DataFrame({
        "entry_id": np.concatenate([np.arange(entries)] * 3),
        "debit": np.concatenate([amount, blank, blank]),
        "credit": np.concatenate([blank, part, rest]),
    })
    return frame.sample(frac=1.0, random_state=3).reset_index(drop=True)


def test_a_large_balanced_ledger_balances_exactly():
    frame = _large_balanced_ledger()
    trial = _evaluate("accounting.trial_balance_zero", LEDGER_ROLES, {"j": frame})
    assert (trial.status, trial.violations, trial.exercised) == ("passed", 0, 1)
    assert _evaluate("accounting.journal_balanced", LEDGER_ROLES, {"j": frame}).status == "passed"


def test_a_large_ledger_a_cent_out_fails():
    frame = _large_balanced_ledger()
    first_credit = frame["credit"].first_valid_index()
    frame.loc[first_credit, "credit"] += 0.01
    trial = _evaluate("accounting.trial_balance_zero", LEDGER_ROLES, {"j": frame})
    assert (trial.status, trial.violations) == ("failed", 1)
    totals = trial.examples[0]
    assert totals["total_credit"] - totals["total_debit"] == Decimal("0.01")
    journal = _evaluate("accounting.journal_balanced", LEDGER_ROLES, {"j": frame})
    assert (journal.status, journal.violations) == ("failed", 1)


CHAIN_ROLES = {"ledger": "b", "entity": "account_id", "period": "period",
               "opening": "opening_balance", "closing": "closing_balance"}


def _chain(periods):
    rows, balance = [], 0.0
    for period in periods:
        rows.append({"account_id": 1, "period": period, "opening_balance": balance,
                     "closing_balance": balance + 10.0})
        balance += 10.0
    return pd.DataFrame(rows[::-1])


@pytest.mark.parametrize("periods", [
    list(range(1, 13)),
    [dt.date(2024, month, 1) for month in range(1, 13)],
    [f"2024-{month:02d}" for month in range(1, 13)],
], ids=["integer-months", "dates", "iso-text"])
def test_periods_chain_in_their_own_order(periods):
    out = _evaluate("accounting.opening_equals_prior_closing", CHAIN_ROLES,
                    {"b": _chain(periods)})
    assert (out.status, out.exercised) == ("passed", 11)


def test_a_period_recorded_twice_for_an_entity_is_a_violation():
    frame = pd.concat([_chain([1, 2, 3]),
                       pd.DataFrame([{"account_id": 1, "period": 2, "opening_balance": 10.0,
                                      "closing_balance": 20.0}])])
    out = _evaluate("accounting.opening_equals_prior_closing", CHAIN_ROLES, {"b": frame})
    assert (out.status, out.violations) == ("failed", 2)


OPENING_ROLES = {"statements": "s", "entity": "account_id", "period": "period",
                 "opening": "opening_balance", "accounts": "a",
                 "account_opening": "opening_balance",
                 "account": {"keys": [["account_id", "account_id"]]}}


def test_the_first_statement_is_the_earliest_period_in_its_own_order():
    accounts = pd.DataFrame({"account_id": [1], "opening_balance": [0.0]})
    statements = pd.DataFrame({"account_id": [1, 1, 1], "period": [10, 2, 11],
                               "opening_balance": [80.0, 0.0, 90.0]})
    out = _evaluate("accounting.first_statement_opening", OPENING_ROLES,
                    {"s": statements, "a": accounts})
    assert (out.status, out.exercised) == ("passed", 1)


def test_every_statement_of_the_earliest_period_is_checked():
    accounts = pd.DataFrame({"account_id": [1], "opening_balance": [0.0]})
    statements = pd.DataFrame({"account_id": [1, 1, 1], "period": [1, 1, 2],
                               "opening_balance": [0.0, 250.0, 10.0]})
    out = _evaluate("accounting.first_statement_opening", OPENING_ROLES,
                    {"s": statements, "a": accounts})
    assert (out.status, out.violations, out.exercised) == ("failed", 1, 2)


def test_an_opening_deposit_is_not_proposed_as_the_account_opening():
    rule = get_rule("accounting.first_statement_opening")
    hints = rule.roles["account_opening"].hints
    assert not any(re.search(hint, "opening_deposit") for hint in hints)
    assert any(re.search(hint, "opening_balance") for hint in hints)


STATEMENT_ROLES = {"statements": "s", "entity": "account_id", "period": "period",
                   "credits": "credits", "debits": "debits", "postings": "p",
                   "posting_entity": "account_id", "posting_time": "posted_at",
                   "posting_amount": "amount"}


def _postings():
    return pd.DataFrame({"account_id": [1, 1, 1],
                         "posted_at": pd.to_datetime(["2024-01-03 10:00:00", "2024-01-31 23:59:59",
                                                      "2024-02-01 00:00:00"]),
                         "amount": [100.0, -30.0, None]})


@pytest.mark.parametrize("unit,periods", [
    ("month", ["2024-01", "2024-02"]),
    ("month", [dt.date(2024, 1, 1), dt.date(2024, 2, 1)]),
    ("month", ["2024-01-01 00:00:00", "2024-02-01 00:00:00"]),
    ("day", [dt.date(2024, 1, 3), dt.date(2024, 2, 1)]),
], ids=["month-text", "month-date", "month-timestamp", "day-date"])
def test_statement_periods_of_any_type_match_their_postings(unit, periods):
    if "00:00:00" in str(periods[0]):
        periods = pd.to_datetime(periods)
    credits = [100.0, 0.0]
    debits = [30.0, 0.0] if unit == "month" else [0.0, 0.0]
    statements = pd.DataFrame({"account_id": [1, 1], "period": periods,
                               "credits": credits, "debits": debits})
    out = _evaluate("accounting.statement_totals_match", STATEMENT_ROLES,
                    {"s": statements, "p": _postings()}, params={"period_unit": unit})
    assert (out.status, out.exercised) == ("passed", 2)


def test_duplicate_statements_for_a_period_are_each_checked():
    statements = pd.DataFrame({"account_id": [1, 1, 1], "period": ["2024-01"] * 3,
                               "credits": [100.0, 100.0, 90.0], "debits": [30.0] * 3})
    out = _evaluate("accounting.statement_totals_match", STATEMENT_ROLES,
                    {"s": statements, "p": _postings()})
    assert (out.violations, out.exercised) == (1, 3)


def test_an_unknown_period_unit_is_refused_before_any_data_is_read():
    binding = RuleBinding(rule="accounting.statement_totals_match", roles=STATEMENT_ROLES,
                          params={"period_unit": "week"})
    with pytest.raises(RuleError, match="period_unit.*week.*day, month"):
        render(get_rule("accounting.statement_totals_match"), binding)


def test_statement_periods_follow_utc_whatever_the_process_zone(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    try:
        postings = pd.DataFrame({"account_id": [1],
                                 "posted_at": pd.to_datetime(["2024-01-31T20:00:00+00:00"]),
                                 "amount": [10.0]})
        statements = pd.DataFrame({"account_id": [1], "period": ["2024-01"],
                                   "credits": [10.0], "debits": [0.0]})
        out = _evaluate("accounting.statement_totals_match", STATEMENT_ROLES,
                        {"s": statements, "p": postings})
    finally:
        monkeypatch.undo()
        time.tzset()
    assert out.status == "passed"


def test_nan_is_not_a_physical_quantity():
    con = _duckdb("CREATE TABLE r AS SELECT * FROM (VALUES (1.0), ('nan'::DOUBLE), (NULL)) v(x)")
    for rule_id, role in (("physical.non_negative", "quantity"),
                          ("physical.kelvin_positive", "temperature")):
        out = _evaluate(rule_id, {"table": "r", role: "x"}, con=con)
        assert (out.violations, out.exercised) == (1, 2), rule_id


def test_running_states_match_without_case_and_nan_draws_nothing():
    con = _duckdb("CREATE TABLE t AS SELECT * FROM (VALUES "
                  "('Running', 5.0, 1400.0), ('RUNNING', 'nan'::DOUBLE, 1400.0), "
                  "('running', 4.0, 'nan'::DOUBLE), ('Idle', 0.0, 0.0)) v(s, a, rpm)")
    out = _evaluate("physical.running_draws_power",
                    {"table": "t", "state": "s", "current": "a", "speed": "rpm"}, con=con)
    assert (out.violations, out.exercised) == (2, 3)


def test_running_states_held_as_integer_codes_compare_as_text():
    con = _duckdb("CREATE TABLE t AS SELECT * FROM (VALUES "
                  "(1, 5.0, 1400.0), (1, 0.0, 1400.0), (0, 0.0, 0.0)) v(s, a, rpm)")
    out = _evaluate("physical.running_draws_power",
                    {"table": "t", "state": "s", "current": "a", "speed": "rpm"},
                    params={"running_values": ["1"]}, con=con)
    assert (out.status, out.violations, out.exercised) == ("failed", 1, 2)


@pytest.mark.parametrize("name,matches", [
    ("item_count", True), ("count", True), ("count_total", True),
    ("account_balance", False), ("discount", False),
])
def test_the_count_hint_matches_whole_words(name, matches):
    hints = get_rule("physical.non_negative").roles["quantity"].hints
    assert any(re.search(hint, name) for hint in hints) is matches
