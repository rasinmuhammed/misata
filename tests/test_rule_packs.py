"""Every shipped rule pack: fixtures hold and break by their pinned counts."""

import copy
import datetime as dt
import json
import re
import sys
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
    "event_labels.window_label_agrees@1": 3,
    "insurance.paid_le_claimed@1": 2, "insurance.resolved_after_filed@1": 1,
    "insurance.filed_within_policy@1": 2,
    "banking.sign_matches_side@1": 3, "banking.reg_e_overdraft_opt_in@1": 2,
    "banking.overdraft_fee_only_when_overdrawn@1": 5, "banking.eod_includes_fees@1": 2,
    "banking.no_activity_after_close@1": 1, "banking.balance_equals_opening_plus_posted@1": 2,
    "banking.statement_totals_include_fees@1": 2,
    "healthcare.claim_after_discharge@1": 2, "healthcare.outcome_after_submission@1": 1,
    "healthcare.admitted_has_no_discharge@1": 2,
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


def test_every_column_role_has_a_hint():
    assert all(spec.hints for r in ALL_RULES for spec in r.roles.values()
               if spec.kind == "column")


def test_rules_without_enforcement_are_the_documented_ones():
    unenforced = {r.id for r in ALL_RULES if not r.enforce}
    assert unenforced == {"physical.running_draws_power", "physical.no_negative_zero"}


def test_every_rule_is_documented():
    root = Path(__file__).resolve().parents[1] / "docs" / "rules"
    for name, pack in builtin_packs().items():
        page = (root / f"{name}.md").read_text()
        for rule in pack.rules:
            assert f"`{rule.key}`" in page and rule.title in page


def test_rule_pages_are_rendered_from_the_packs():
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / "tools"))
    try:
        import rule_docs
    finally:
        sys.path.pop(0)
    pages, target = rule_docs.pages(), root / "docs" / "rules"
    assert {path.name for path in target.glob("*.md")} == set(pages)
    stale = [name for name, text in pages.items()
             if (target / name).read_text(encoding="utf-8") != text]
    assert not stale, f"{stale} are stale: run python tools/rule_docs.py"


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


def test_an_unconverted_line_leaves_its_entry_unchecked_for_the_imbalance():
    lines = pd.DataFrame({"entry_id": [1, 1, 2, 2], "debit": ["100", None, "5", None],
                          "credit": [None, "abc", None, "5"]})
    journal = _evaluate("accounting.journal_balanced", LEDGER_ROLES, {"j": lines})
    assert (journal.status, journal.violations) == ("failed", 1)
    assert "1 value of j.credit is not finite DOUBLE" in journal.reason
    trial = _evaluate("accounting.trial_balance_zero", LEDGER_ROLES, {"j": lines})
    assert (trial.status, trial.violations) == ("failed", 1)


def test_an_unconverted_line_leaves_only_its_own_entry_unchecked():
    lines = pd.DataFrame({"entry_id": [1, 1, 2, 2], "debit": ["100", None, "5", None],
                          "credit": [None, "abc", None, "4"]})
    out = _evaluate("accounting.journal_balanced", LEDGER_ROLES, {"j": lines})
    assert out.violations == 2


def test_an_unconverted_posting_leaves_its_statement_unchecked():
    postings = pd.DataFrame({"account_id": [1, 1, 2],
                             "posted_at": ["2024-01-03", "2024-01-09", "2024-01-05"],
                             "amount": ["100", "abc", "7"]})
    statements = pd.DataFrame({"account_id": [1, 1, 2],
                               "period": ["2024-01", "2024-02", "2024-01"],
                               "credits": [150.0, 0.0, 6.0], "debits": [0.0, 0.0, 0.0]})
    out = _evaluate("accounting.statement_totals_match", STATEMENT_ROLES,
                    {"s": statements, "p": postings})
    assert (out.violations, out.exercised) == (2, 4)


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


# --------------------------------------------------------------------------- #
# Window labels: the rule says exactly what the window_labels declaration does
# --------------------------------------------------------------------------- #

WINDOW_ROLES = {"rows": "r", "rows_time": "t", "rows_entity": "unit", "label": "soon",
                "events": "e", "events_time": "t", "events_entity": "unit",
                "events_kind": "failed"}


def _window_spec(window, where):
    from misata.schema import WindowEvent, WindowLabel

    return WindowLabel(table="r", time_column="t", entity_key="unit", label_column="soon",
                       window=window, event=WindowEvent(table="e", time_column="t",
                                                        entity_key="unit", where=where))


def _window_rule(rows, events, window, values=("1",)):
    return _evaluate("event_labels.window_label_agrees", WINDOW_ROLES, {"r": rows, "e": events},
                     params={"event_values": list(values), "window": window})


def _random_cycles(rng, n=400):
    rows = pd.DataFrame({"unit": rng.integers(0, 12, n).astype("float64"),
                         "t": rng.integers(0, 200, n).astype("float64")})
    rows.loc[rng.random(n) < 0.05, "t"] = np.nan
    rows.loc[rng.random(n) < 0.05, "unit"] = np.nan
    events = pd.DataFrame({"unit": rng.integers(0, 12, 60).astype("float64"),
                           "t": rng.integers(0, 220, 60).astype("float64"),
                           "failed": rng.integers(0, 2, 60)})
    events.loc[rng.random(60) < 0.1, "t"] = np.nan
    return rows, events


@pytest.mark.parametrize("seed", range(5))
def test_the_rule_agrees_with_the_declaration_on_numeric_times(seed):
    from misata.windowlabels import apply_window_labels

    rng = np.random.default_rng(seed)
    rows, events = _random_cycles(rng)
    labelled = apply_window_labels(rows, events, _window_spec(10, {"failed": 1}))
    assert 0 < labelled["soon"].sum() < len(labelled)
    out = _window_rule(labelled, events, 10)
    assert (out.status, out.exercised) == ("passed", len(rows))
    flipped = rng.choice(len(rows), size=7, replace=False)
    labelled.loc[flipped, "soon"] = 1 - labelled.loc[flipped, "soon"]
    assert _window_rule(labelled, events, 10).violations == 7


@pytest.mark.parametrize("seed", range(3))
def test_the_rule_agrees_with_the_declaration_on_durations(seed):
    from misata.windowlabels import apply_window_labels

    rng = np.random.default_rng(seed)
    start = pd.Timestamp("2025-01-01")
    rows = pd.DataFrame({"unit": rng.integers(0, 6, 300),
                         "t": start + pd.to_timedelta(rng.integers(0, 30 * 24, 300), unit="h")})
    events = pd.DataFrame({"unit": rng.integers(0, 6, 40),
                           "t": start + pd.to_timedelta(rng.integers(0, 31 * 24, 40), unit="h"),
                           "failed": rng.choice(["paid", "refunded"], 40)})
    events = pd.concat([events, rows.iloc[:5].assign(t=rows["t"].iloc[:5] + pd.Timedelta("24h"),
                                                    failed="paid")], ignore_index=True)
    labelled = apply_window_labels(rows, events, _window_spec("24h", {"failed": "paid"}))
    out = _window_rule(labelled, events, "24h", ["paid"])
    assert (out.status, out.exercised) == ("passed", len(rows))
    assert labelled["soon"].iloc[:5].tolist() == [1] * 5
    labelled.loc[:4, "soon"] = 0
    assert _window_rule(labelled, events, "24h", ["paid"]).violations == 5


def test_a_row_without_a_time_or_entity_is_labelled_zero():
    rows = pd.DataFrame({"unit": [1.0, np.nan, 1.0, 1.0], "t": [np.nan, 5.0, 5.0, 5.0],
                         "soon": [1, 1, 0, 1]})
    events = pd.DataFrame({"unit": [1.0, np.nan, 1.0], "t": [5.0, 5.0, np.nan],
                           "failed": [0, 1, 1]})
    out = _window_rule(rows, events, 3)
    assert (out.violations, out.exercised) == (3, 4)


@pytest.mark.parametrize("column,values", [
    ([0, 1], ["1"]), ([False, True], ["true"]), ([0.0, 1.0], ["1"]), (["no", "yes"], ["yes"]),
], ids=["integer", "boolean", "float", "text"])
def test_event_values_compare_as_the_kind_column_type(column, values):
    rows = pd.DataFrame({"unit": [1, 1], "t": [1, 4], "soon": [0, 1]})
    events = pd.DataFrame({"unit": [1, 1], "t": [3, 5], "failed": column})
    assert _window_rule(rows, events, 2, values).status == "passed"


def test_a_nan_time_is_not_a_time():
    con = _duckdb("CREATE TABLE r AS SELECT * FROM (VALUES (1, 1.0, 0), (1, 2.0, 0), "
                  "(1, 'nan'::DOUBLE, 0)) v(unit, t, soon)")
    con.execute("CREATE TABLE e AS SELECT 1 AS unit, 5.0 AS t, 1 AS failed")
    out = _evaluate("event_labels.window_label_agrees", WINDOW_ROLES,
                    params={"event_values": ["1"], "window": 2}, con=con)
    assert out.violations == 1 and "not finite DOUBLE" in out.reason


def test_a_label_that_is_not_zero_or_one_is_a_violation():
    rows = pd.DataFrame({"unit": [1, 1, 1], "t": [1, 2, 3], "soon": [0.5, None, 0]})
    events = pd.DataFrame({"unit": [1], "t": [9], "failed": [1]})
    assert _window_rule(rows, events, 2).violations == 2


def test_the_window_label_attests_by_name_on_a_real_schema(tmp_path):
    import misata
    from misata.attestation import attest
    from misata.explain import explain

    config = misata.compat.from_dict_schema({
        "name": "fleet", "seed": 3,
        "tables": {"readings": {"rows": 400, "columns": {
            "reading_id": {"type": "int", "unique": True, "min": 1, "max": 400},
            "unit_id": {"type": "int", "min": 1, "max": 8},
            "cycle": {"type": "int", "min": 1, "max": 60},
            "machine_failure": {"type": "categorical", "choices": [0, 1],
                                "probabilities": [0.9, 0.1]}}}},
        "window_labels": [{"table": "readings", "time_column": "cycle",
                           "entity_key": "unit_id", "label_column": "failure_within_5",
                           "window": 5, "event": {"table": "readings", "time_column": "cycle",
                                                  "entity_key": "unit_id",
                                                  "where": {"machine_failure": 1}}}]})
    tables = misata.generate_from_schema(config)
    out = tmp_path / "out"
    out.mkdir()
    tables["readings"].to_csv(out / "readings.csv", index=False)
    result = attest(out, config)
    assert result.passed, result.summary()
    (entry,) = [r for r in result.rules if r["rule"] == "event_labels.window_label_agrees"]
    assert entry["status"] == "passed"
    assert "event_labels.window_label_agrees" in explain(config).summary()


# --------------------------------------------------------------------------- #
# Insurance
# --------------------------------------------------------------------------- #

CLAIM_ROLES = {"claims": "c", "paid": "paid", "claimed": "claimed"}


def test_a_dataset_with_nothing_paid_does_not_exercise_paid_le_claimed():
    claims = pd.DataFrame({"paid": [None, None], "claimed": [100.0, 50.0]})
    out = _evaluate("insurance.paid_le_claimed", CLAIM_ROLES, {"c": claims})
    assert (out.status, out.exercised) == ("not_exercised", 0)


def test_a_nan_amount_is_a_violation():
    con = _duckdb("CREATE TABLE c AS SELECT * FROM (VALUES (10.0, 'nan'::DOUBLE), "
                  "('nan'::DOUBLE, 10.0), (5.0, 10.0)) v(paid, claimed)")
    out = _evaluate("insurance.paid_le_claimed", CLAIM_ROLES, con=con)
    assert out.violations == 2


FILED_ROLES = {"claims": "c", "filed": "filed_on", "policies": "p", "start": "start_date",
               "end": "end_date", "policy": {"keys": [["policy_id", "policy_id"]]}}


def test_an_open_ended_policy_covers_every_later_claim():
    policies = pd.DataFrame({"policy_id": [1, 2],
                             "start_date": pd.to_datetime(["2024-01-01", "2024-01-01"]),
                             "end_date": pd.to_datetime([None, "2024-06-30"])})
    claims = pd.DataFrame({"policy_id": [1, 2, 2, 3],
                           "filed_on": pd.to_datetime(["2031-05-01", "2024-07-01", None,
                                                       "1999-01-01"])})
    out = _evaluate("insurance.filed_within_policy", FILED_ROLES, {"c": claims, "p": policies})
    assert (out.violations, out.exercised) == (1, 2)


@pytest.mark.parametrize("end,violations", [
    (pd.Timestamp("2024-06-30"), 0), (pd.Timestamp("2024-06-30 12:00"), 1),
], ids=["date-end-covers-the-day", "timestamp-end-is-an-instant"])
def test_a_date_end_covers_its_whole_last_day(end, violations):
    policies = pd.DataFrame({"policy_id": [1], "start_date": [pd.Timestamp("2024-01-01")],
                             "end_date": [end]})
    claims = pd.DataFrame({"policy_id": [1, 1],
                           "filed_on": pd.to_datetime(["2024-06-30 15:00", "2024-07-01 00:00"])})
    out = _evaluate("insurance.filed_within_policy", FILED_ROLES, {"c": claims, "p": policies})
    assert (out.violations, out.exercised) == (1 + violations, 2)


def test_a_date_end_held_as_a_date_covers_its_whole_last_day():
    con = _duckdb("CREATE TABLE p AS SELECT 1 AS policy_id, DATE '2024-01-01' AS start_date, "
                  "DATE '2024-06-30' AS end_date")
    con.execute("CREATE TABLE c AS SELECT 1 AS policy_id, "
                "TIMESTAMP '2024-06-30 15:00:00' AS filed_on")
    out = _evaluate("insurance.filed_within_policy", FILED_ROLES, con=con)
    assert (out.status, out.exercised) == ("passed", 1)


def test_a_claim_is_resolved_on_or_after_filing():
    claims = pd.DataFrame({"filed_at": pd.to_datetime(["2024-03-01", "2024-03-01", "2024-03-02"]),
                           "closed_at": pd.to_datetime(["2024-03-01", None, "2024-03-01"])})
    out = _evaluate("insurance.resolved_after_filed",
                    {"claims": "c", "filed": "filed_at", "resolved": "closed_at"}, {"c": claims})
    assert (out.violations, out.exercised) == (1, 2)


def test_insurance_rules_are_suggested_from_column_names():
    from misata.rules.suggest import suggest_bindings

    tables = {"claims": [("claim_id", "integer"), ("policy_id", "integer"),
                         ("amount_claimed", "numeric"), ("amount_paid", "numeric"),
                         ("filed_at", "temporal"), ("settled_at", "temporal")],
              "policies": [("policy_id", "integer"), ("start_date", "temporal"),
                           ("end_date", "temporal")]}
    found = {b.rule for b in suggest_bindings(
        tables, [("policies", "policy_id", "claims", "policy_id")])}
    assert {"insurance.paid_le_claimed", "insurance.resolved_after_filed",
            "insurance.filed_within_policy"} <= found


def test_a_label_that_does_not_convert_is_counted_once():
    rows = pd.DataFrame({"unit": [1, 1], "t": [1, 2], "soon": ["abc", "0"]})
    events = pd.DataFrame({"unit": [1], "t": [9], "failed": [1]})
    out = _window_rule(rows, events, 2)
    assert (out.status, out.violations, out.exercised) == ("failed", 1, 2)


@pytest.mark.parametrize("paid,claimed", [("abc", "10"), ("abc", "xyz"), ("nan", "10")])
def test_a_row_with_unconvertible_amounts_is_counted_once(paid, claimed):
    claims = pd.DataFrame({"paid": [paid, "5"], "claimed": [claimed, "10"]})
    out = _evaluate("insurance.paid_le_claimed", CLAIM_ROLES, {"c": claims})
    assert (out.violations, out.exercised) == (1, 2)


def test_an_unconvertible_row_is_counted_once_in_every_shipped_row_rule():
    claims = pd.DataFrame({"filed_at": ["2024-03-01", "garbage"],
                           "closed_at": ["2024-03-02", "2024-01-01"]})
    out = _evaluate("insurance.resolved_after_filed",
                    {"claims": "c", "filed": "filed_at", "resolved": "closed_at"}, {"c": claims})
    assert (out.violations, out.exercised) == (1, 2)
    con = _duckdb("CREATE TABLE r AS SELECT * FROM (VALUES ('-1'), ('x'), ('2')) v(q)")
    out = _evaluate("physical.non_negative", {"table": "r", "quantity": "q"}, con=con)
    assert (out.violations, out.exercised) == (2, 3)


def test_claims_bound_to_filed_within_policy_use_the_whole_last_day(tmp_path):
    import misata
    from misata.attestation import attest

    config = misata.compat.from_dict_schema({
        "name": "cover", "seed": 11,
        "tables": {
            "policies": {"rows": 40, "columns": {
                "policy_id": {"type": "int", "unique": True, "min": 1, "max": 40},
                "start_date": {"type": "date", "start": "2024-01-01", "end": "2024-01-01"},
                "end_date": {"type": "date", "start": "2024-01-02", "end": "2024-01-03"}}},
            "claims": {"rows": 600, "columns": {
                "claim_id": {"type": "int", "unique": True, "min": 1, "max": 600},
                "policy_id": {"type": "foreign_key"},
                "filed_at": {"type": "datetime", "start": "2023-12-25",
                             "end": "2024-01-10"}}}},
        "relationships": [{"parent_table": "policies", "child_table": "claims",
                           "parent_key": "policy_id", "child_key": "policy_id"}],
        "rules": [{"rule": "insurance.filed_within_policy", "roles": {
            "claims": "claims", "filed": "filed_at", "policies": "policies",
            "start": "start_date", "end": "end_date"}}]})
    tables = misata.generate_from_schema(config)
    claims = tables["claims"].merge(tables["policies"], on="policy_id")
    end = pd.to_datetime(claims["end_date"])
    filed = pd.to_datetime(claims["filed_at"])
    assert (filed < end + pd.Timedelta(days=1)).all()
    assert ((filed > end) & (filed.dt.normalize() == end)).any()
    out = tmp_path / "out"
    out.mkdir()
    for name, frame in tables.items():
        frame.to_csv(out / f"{name}.csv", index=False)
    result = attest(out, config)
    assert result.passed, result.summary()
    assert [r["status"] for r in result.rules] == ["passed"]


# --------------------------------------------------------------------------- #
# Banking: every rule bound to one generated bank holds and certifies by name
# --------------------------------------------------------------------------- #

POSTINGS = {"posting_entity": "account_id", "posting_time": "transaction_date",
            "posting_amount": "signed_amount", "posting_status": "status"}
FEES = {"fee_entity": "account_id", "fee_time": "fee_date", "fee_amount": "amount"}
BANK_RULES = [
    {"rule": "banking.sign_matches_side", "params": {"credit_categories": ["salary", "refund"]},
     "roles": {"transactions": "transactions", "amount": "amount", "signed": "signed_amount",
               "direction": "direction", "category": "category", "accounts": "accounts",
               "side": "account_side"}},
    {"rule": "banking.reg_e_overdraft_opt_in", "params": {"card_channels": ["card", "atm"]},
     "roles": {"fees": "fees", "fee_type": "fee_type", "transactions": "transactions",
               "channel": "channel", "recurring": "is_recurring",
               "eligible": "overdraft_eligible", "accounts": "accounts",
               "opted_in": "overdraft_opt_in"}},
    {"rule": "banking.overdraft_fee_only_when_overdrawn",
     "roles": {"fees": "fees", "fee_reference": "transaction_id", "fee_type": "fee_type", **FEES,
               "postings": "transactions", "posting_id": "transaction_id", **POSTINGS,
               "accounts": "accounts", "account_key": "account_id",
               "opening": "opening_balance"}},
    {"rule": "banking.eod_includes_fees",
     "roles": {"balances": "daily_balances", "entity": "account_id", "day": "balance_date",
               "opening": "opening_balance", "closing": "closing_balance",
               "postings": "transactions", **POSTINGS, "fees": "fees", **FEES}},
    {"rule": "banking.no_activity_after_close",
     "roles": {"transactions": "transactions", "time": "transaction_date",
               "accounts": "accounts", "closed_at": "closed_at"}},
    {"rule": "banking.balance_equals_opening_plus_posted",
     "roles": {"accounts": "accounts", "account_key": "account_id", "balance": "balance",
               "opening": "opening_balance", "postings": "transactions", **POSTINGS,
               "fees": "fees", **FEES}},
    {"rule": "banking.statement_totals_include_fees",
     "roles": {"statements": "statements", "entity": "account_id", "period": "period",
               "credits": "credits", "debits": "debits", "postings": "transactions",
               **POSTINGS, "fees": "fees", **FEES}},
]


def _bank_spec() -> dict:
    from test_sourced_stock_flow import BANK_MINI

    spec = copy.deepcopy(BANK_MINI)
    tables = spec["tables"]
    tables["accounts"]["columns"].update({
        "account_side": {"type": "categorical", "choices": ["deposit"]},
        "opened_at": {"type": "datetime", "start": "2023-01-01", "end": "2023-12-31"},
        "closed_at": {"type": "date", "start": "2024-02-01", "end": "2024-12-31"}})
    tables["transactions"]["columns"].update({
        "transaction_date": {"type": "datetime", "start": "2024-01-01", "end": "2024-03-31"},
        "category": {"type": "categorical",
                     "choices": ["salary", "refund", "groceries", "rent", "cash"]},
        "direction": {"type": "categorical", "choices": ["credit", "debit"]},
        "amount": {"type": "float", "min": 1, "max": 260, "decimals": 2},
        "signed_amount": {"type": "float",
                          "formula": "where(direction == 'credit', amount, -amount)"},
        "is_recurring": {"type": "boolean"},
        "overdraft_eligible": {"type": "boolean", "formula": (
            "((channel != 'card') & (channel != 'atm')) | is_recurring "
            "| @accounts.overdraft_opt_in")}})
    tables["statements"] = {"rows": 1, "columns": {
        "account_id": {"type": "integer"}, "period": {"type": "string"},
        "opening_balance": {"type": "float"}, "credits": {"type": "float"},
        "debits": {"type": "float"}, "closing_balance": {"type": "float"}}}
    spec["relationships"][0]["parent_time"] = "opened_at"
    fee = spec["stock_flows"][0]["fee"]
    fee.pop("entity_where")
    fee["where"] = {"overdraft_eligible": True}
    spec["relationships"].append({"parent_table": "accounts", "child_table": "statements",
                                  "parent_key": "account_id", "child_key": "account_id"})
    monthly = copy.deepcopy(spec["stock_flows"][0])
    monthly.update(table="statements", period_column="period", period_unit="month",
                   fee=None, entity={"table": "accounts", "key": "account_id",
                                     "opening_column": "opening_balance"})
    spec["stock_flows"].append(monthly)
    spec["rules"] = copy.deepcopy(BANK_RULES)
    return spec


@pytest.fixture(scope="module")
def bank_certificate(tmp_path_factory):
    import warnings

    import misata
    from misata.attestation import attest

    config = misata.compat.from_dict_schema(_bank_spec())
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(config)
    out = tmp_path_factory.mktemp("bank")
    for name, frame in tables.items():
        frame.to_csv(out / f"{name}.csv", index=False)
    return tables, attest(out, config)


def test_every_banking_rule_holds_on_a_generated_bank(bank_certificate):
    tables, result = bank_certificate
    assert result.passed, result.summary()
    declared = [r for r in result.rules if r["source"] == "declared"]
    assert sorted(r["rule"] for r in declared) == sorted(b["rule"] for b in BANK_RULES)
    assert [r["status"] for r in result.rules] == ["passed"] * len(result.rules)
    implied = {(r["rule"], r["table"]) for r in result.rules if r["source"] == "implied"}
    assert implied == {("accounting.opening_equals_prior_closing", "daily_balances"),
                       ("accounting.opening_equals_prior_closing", "statements")}
    assert tables["transactions"]["direction"].isin(["credit", "debit"]).all()
    charged = (tables["fees"][["transaction_id"]].merge(tables["transactions"], on="transaction_id")
               .merge(tables["accounts"], on="account_id"))
    declined = ~charged["overdraft_opt_in"].astype(bool)
    one_time_card = charged["channel"].isin(["card", "atm"]) & ~charged["is_recurring"].astype(bool)
    assert (declined & charged["channel"].eq("ach")).any()
    assert not (declined & one_time_card).any()
    closed = pd.to_datetime(charged["closed_at"]) + pd.Timedelta(days=1)
    assert (pd.to_datetime(charged["transaction_date"]) < closed).all()


def _attested(spec: dict, tmp_path):
    import warnings

    import misata
    from misata.attestation import attest

    config = misata.compat.from_dict_schema(spec)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(config)
    for name, frame in tables.items():
        frame.to_csv(tmp_path / f"{name}.csv", index=False)
    return tables, attest(tmp_path, config)


CLOSING_BANK = {
    "name": "closing", "seed": 8,
    "tables": {
        "accounts": {"rows": 40, "columns": {
            "account_id": {"type": "int", "unique": True, "min": 1, "max": 40},
            "opened_at": {"type": "datetime", "start": "2023-01-01", "end": "2023-12-31"},
            "closed_at": {"type": "date", "start": "2024-02-01", "end": "2024-03-31"}}},
        "transactions": {"rows": 900, "columns": {
            "transaction_id": {"type": "int", "unique": True, "min": 1, "max": 900},
            "account_id": {"type": "foreign_key"},
            "transaction_date": {"type": "datetime", "start": "2024-01-01",
                                 "end": "2024-06-30"}}}},
    "relationships": [{"parent_table": "accounts", "child_table": "transactions",
                       "parent_key": "account_id", "child_key": "account_id",
                       "parent_time": "opened_at"}],
    "rules": [{"rule": "banking.no_activity_after_close", "roles": {
        "transactions": "transactions", "time": "transaction_date", "accounts": "accounts",
        "closed_at": "closed_at"}}],
}


def test_no_transaction_falls_after_its_account_closed(tmp_path):
    tables, result = _attested(CLOSING_BANK, tmp_path)
    assert result.passed, result.summary()
    (entry,) = result.rules
    assert (entry["status"], entry["exercised"]["observed"]) == ("passed", "900")
    joined = tables["transactions"].merge(tables["accounts"], on="account_id")
    closed = pd.to_datetime(joined["closed_at"])
    assert (pd.to_datetime(joined["transaction_date"]) < closed + pd.Timedelta(days=1)).all()


HEALTHCARE_RULES = [
    {"rule": "healthcare.claim_after_discharge", "roles": {
        "claims": "claims", "submitted": "submitted_at", "encounters": "encounters",
        "type": "encounter_type", "discharged": "discharged_at"}},
    {"rule": "healthcare.outcome_after_submission", "roles": {
        "claims": "claims", "submitted": "submitted_at", "decided": "decided_at"}},
    {"rule": "healthcare.admitted_has_no_discharge", "roles": {
        "encounters": "encounters", "status": "status", "discharged": "discharged_at"}},
]
HOSPITAL = {
    "name": "hospital", "seed": 12,
    "tables": {
        "encounters": {"rows": 200, "columns": {
            "encounter_id": {"type": "int", "unique": True, "min": 1, "max": 200},
            "encounter_type": {"type": "categorical", "choices": ["inpatient", "outpatient"],
                               "probabilities": [0.4, 0.6]},
            "status": {"type": "categorical", "choices": ["admitted", "discharged"],
                       "probabilities": [0.2, 0.8]},
            "discharged_at": {"type": "datetime", "start": "2024-01-01", "end": "2024-06-30"}}},
        "claims": {"rows": 500, "columns": {
            "claim_id": {"type": "int", "unique": True, "min": 1, "max": 500},
            "encounter_id": {"type": "foreign_key"},
            "submitted_at": {"type": "datetime", "start": "2024-01-01", "end": "2024-07-31"},
            "decided_at": {"type": "datetime", "start": "2024-01-01", "end": "2024-08-31"}}}},
    "relationships": [{"parent_table": "encounters", "child_table": "claims",
                       "parent_key": "encounter_id", "child_key": "encounter_id",
                       "filters": {"status": "discharged"}}],
    "rules": HEALTHCARE_RULES,
}


def test_every_healthcare_rule_holds_on_a_generated_hospital(tmp_path):
    tables, result = _attested(HOSPITAL, tmp_path)
    assert result.passed, result.summary()
    assert sorted(r["rule"] for r in result.rules) == sorted(b["rule"] for b in HEALTHCARE_RULES)
    assert [r["status"] for r in result.rules] == ["passed"] * 3
    encounters = tables["encounters"]
    assert encounters.loc[encounters["status"] == "admitted", "discharged_at"].isna().all()


def test_banking_and_healthcare_rules_are_suggested_from_column_names():
    from misata.rules.suggest import suggest_bindings

    tables = {
        "accounts": [("account_id", "integer"), ("opening_balance", "numeric"),
                     ("balance", "numeric"), ("overdraft_opt_in", "boolean"),
                     ("account_side", "string"), ("closed_at", "temporal")],
        "transactions": [("transaction_id", "integer"), ("account_id", "integer"),
                         ("transaction_date", "temporal"), ("amount", "numeric"),
                         ("signed_amount", "numeric"), ("direction", "string"),
                         ("category", "string"), ("channel", "string"),
                         ("is_recurring", "boolean"), ("overdraft_eligible", "boolean"),
                         ("status", "string")],
        "fees": [("fee_id", "integer"), ("account_id", "integer"),
                 ("transaction_id", "integer"), ("fee_date", "temporal"),
                 ("amount", "numeric"), ("fee_type", "string")],
        "daily_balances": [("account_id", "integer"), ("balance_date", "string"),
                           ("opening_balance", "numeric"), ("closing_balance", "numeric")],
        "statements": [("account_id", "integer"), ("period", "string"),
                       ("credits", "numeric"), ("debits", "numeric")],
        "encounters": [("encounter_id", "integer"), ("encounter_type", "string"),
                       ("status", "string"), ("discharged_at", "temporal")],
        "claims": [("claim_id", "integer"), ("encounter_id", "integer"),
                   ("submitted_at", "temporal"), ("decided_at", "temporal")]}
    relationships = [("accounts", "account_id", "transactions", "account_id"),
                     ("transactions", "transaction_id", "fees", "transaction_id"),
                     ("encounters", "encounter_id", "claims", "encounter_id")]
    found = {b.rule: b for b in suggest_bindings(tables, relationships)}
    assert {rule for rule in found if rule.startswith(("banking.", "healthcare."))} == {
        "banking.reg_e_overdraft_opt_in", "banking.overdraft_fee_only_when_overdrawn",
        "banking.eod_includes_fees", "banking.no_activity_after_close",
        "banking.balance_equals_opening_plus_posted", "banking.statement_totals_include_fees",
        "healthcare.claim_after_discharge", "healthcare.outcome_after_submission",
        "healthcare.admitted_has_no_discharge"}
    overdraft = found["banking.overdraft_fee_only_when_overdrawn"].roles
    assert (overdraft["posting_amount"], overdraft["fee_amount"]) == ("signed_amount", "amount")


def test_claims_that_may_attach_to_an_undischarged_stay_are_refused():
    import misata
    from misata.feasibility import find_conflicts

    spec = copy.deepcopy(HOSPITAL)
    spec["relationships"][0].pop("filters")
    conflicts = find_conflicts(misata.compat.from_dict_schema(spec))
    assert [c.kind for c in conflicts] == ["rule_unenforceable"]
    (conflict,) = conflicts
    assert conflict.declarations == ["rules: healthcare.claim_after_discharge@1"]
    assert "encounters.discharged_at can be empty" in conflict.arithmetic
    assert "filters on relationship encounters -> claims" in conflict.remedy
