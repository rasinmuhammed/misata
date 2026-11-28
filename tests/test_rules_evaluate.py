"""Evaluating bound rules in DuckDB, running fixtures and validating packs."""

import json

import pandas as pd
import pytest
import yaml
from click.testing import CliRunner
from rules_support import SUPPORT_PACK

from misata.cli import main
from misata.rules import RuleError, RulePack
from misata.rules.evaluate import (
    connect_frames,
    evaluate_rule,
    missing_bindings,
    run_fixture,
    validate_pack,
)
from misata.rules.render import render
from misata.schema import RuleBinding

PACK = """
pack: demo
description: Rules for tests.
rules:
  - id: demo.paid_le_claimed
    version: 1
    title: A claim is never paid above the amount claimed
    statement: For every claim, the amount paid is at most the amount claimed.
    roles:
      claims: {kind: table}
      paid: {kind: column, table: claims, type: numeric}
      claimed: {kind: column, table: claims, type: numeric}
    violations: SELECT COUNT(*) FROM {claims} WHERE {paid} > {claimed}
    examples: SELECT * FROM {claims} WHERE {paid} > {claimed}
    enforce:
      - constraint: {type: inequality, table: "{claims}", column_a: "{paid}", operator: "<=", column_b: "{claimed}", action: cap}
    fixtures:
      positive: {roles: {claims: c, paid: p, claimed: q}, tables: {c: [{p: 1, q: 2}]}, violations: 0}
      negative: {roles: {claims: c, paid: p, claimed: q}, tables: {c: [{p: 3, q: 2}, {p: 1, q: 2}]}, violations: 1}
"""


def _pack(text=PACK):
    return RulePack.model_validate(yaml.safe_load(text))


RULE = _pack().rules[0]
BINDING = RuleBinding(rule="demo.paid_le_claimed", roles={"claims": "c", "paid": "p", "claimed": "q"})


def test_positive_and_negative_fixtures():
    assert run_fixture(RULE, "positive").status == "passed"
    neg = run_fixture(RULE, "negative")
    assert (neg.status, neg.violations, neg.exercised) == ("failed", 1, 2)
    assert neg.examples == [{"p": 3.0, "q": 2.0}]


def test_examples_are_capped():
    frame = pd.DataFrame({"p": [float(n + 10) for n in range(7)] + [1.0], "q": [5.0] * 8})
    out = evaluate_rule(connect_frames({"c": frame}), RULE, BINDING, examples=5)
    assert (out.status, out.violations, out.exercised) == ("failed", 7, 8)
    assert len(out.examples) == 5


def test_empty_applicability_is_not_exercised():
    out = evaluate_rule(connect_frames({"c": pd.DataFrame({"p": [], "q": []})}), RULE, BINDING)
    assert out.status == "not_exercised" and out.reason == "applies to no rows"
    assert out.violations is None and out.exercised == 0


def test_missing_tables_and_columns_are_named_and_not_exercised():
    con = connect_frames({"c": pd.DataFrame({"p": [1.0]})})
    rendered = render(RULE, BINDING)
    assert missing_bindings(con, rendered) == ["column c.q"]
    assert missing_bindings(connect_frames({}), rendered) == ["table c"]
    assert evaluate_rule(connect_frames({}), RULE, BINDING).reason == "table c not found"
    out = evaluate_rule(con, RULE, BINDING)
    assert out.status == "not_exercised" and out.reason == "column c.q not found"
    assert out.violations is None and out.exercised is None


def test_column_names_resolve_as_duckdb_resolves_them():
    con = connect_frames({"C": pd.DataFrame({"P": [3.0], "Q": [2.0]})})
    assert evaluate_rule(con, RULE, BINDING).violations == 1


def test_outcome_names_the_rule_and_serialises():
    out = run_fixture(RULE, "negative")
    assert out.key == "demo.paid_le_claimed@1[c]"
    data = json.loads(json.dumps(out.to_dict()))
    assert data["rule"] == "demo.paid_le_claimed" and data["version"] == 1
    assert data["status"] == "failed" and data["table"] == "c"
    assert data["invariant"] == "rule.demo.paid_le_claimed@1[c]"
    assert "SELECT COUNT(*)" in data["sql"]


def test_temporal_fixture_values_are_cast_and_joins_resolve():
    pack = _pack(SUPPORT_PACK)
    within = next(r for r in pack.rules if r.id == "insurance.filed_within_policy")
    assert run_fixture(within, "positive").status == "passed"
    neg = run_fixture(within, "negative")
    assert (neg.violations, neg.exercised) == (2, 3)
    assert {str(row["f"])[:10] for row in neg.examples} == {"2023-12-31", "2025-01-01"}


def test_a_rule_without_the_fixture_is_refused():
    rule = RULE.model_copy(update={"fixtures": {"positive": RULE.fixtures["positive"]}})
    with pytest.raises(RuleError, match="demo.paid_le_claimed@1.*negative"):
        run_fixture(rule, "negative")


def test_validate_pack_accepts_a_sound_pack():
    assert validate_pack(_pack()) == []
    assert validate_pack(_pack(SUPPORT_PACK)) == []


def test_validate_pack_reports_a_wrong_fixture_count():
    problems = validate_pack(_pack(PACK.replace("violations: 1}", "violations: 5}")))
    assert len(problems) == 1
    assert "demo.paid_le_claimed@1" in problems[0] and "expected 5, observed 1" in problems[0]


def test_validate_pack_reports_an_unexercised_positive_fixture():
    text = PACK.replace("tables: {c: [{p: 1, q: 2}]}, violations: 0", "tables: {c: []}, violations: 0")
    problems = validate_pack(_pack(text))
    assert len(problems) == 1 and "positive fixture" in problems[0]
    assert "not exercised" in problems[0]


def test_validate_pack_dry_runs_sql_on_typed_empty_tables():
    text = PACK.replace("WHERE {paid} > {claimed}\n    examples",
                        "WHERE {paid} > {claimed} || 'x'\n    examples")
    problems = validate_pack(_pack(text))
    assert any("dry run" in line and "violations" in line for line in problems)


def test_validate_pack_requires_one_integer_from_violations():
    text = PACK.replace("SELECT COUNT(*) FROM {claims} WHERE {paid} > {claimed}\n",
                        "SELECT {paid} FROM {claims}\n")
    problems = validate_pack(_pack(text))
    assert any("violations" in line and "one integer" in line for line in problems)


def _write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text)
    return path


def test_cli_validate_exit_codes(tmp_path):
    good_pack = _write(tmp_path, "good.yaml", PACK)
    bad_pack = _write(tmp_path, "bad.yaml", PACK.replace("violations: 1}", "violations: 5}"))
    runner = CliRunner()
    assert runner.invoke(main, ["rules", "validate"]).exit_code == 0
    assert runner.invoke(main, ["rules", "validate", str(bad_pack)]).exit_code == 1
    out = json.loads(runner.invoke(main, ["rules", "validate", str(good_pack), "--json"]).output)
    assert out["ok"] and out["data"]["packs"] == [
        {"pack": "demo", "rules": 1, "problems": []}]


def test_cli_validate_reports_problems_in_the_envelope(tmp_path):
    bad_pack = _write(tmp_path, "bad.yaml", PACK.replace("violations: 1}", "violations: 5}"))
    result = CliRunner().invoke(main, ["rules", "validate", str(bad_pack), "--json"])
    out = json.loads(result.output)
    assert out["exit_code"] == 1 and not out["ok"]
    [pack] = out["data"]["packs"]
    assert pack["pack"] == "demo" and "expected 5, observed 1" in pack["problems"][0]


def test_cli_validate_names_shipped_packs():
    result = CliRunner().invoke(main, ["rules", "validate", "physical", "--json"])
    out = json.loads(result.output)
    assert out["ok"] and [p["pack"] for p in out["data"]["packs"]] == ["physical"]


def test_cli_validate_reports_an_invalid_pack_as_a_problem(tmp_path):
    invalid = _write(tmp_path, "invalid.yaml", PACK.replace("{claimed}\n    examples",
                                                            "{nope}\n    examples"))
    out = json.loads(CliRunner().invoke(main, ["rules", "validate", str(invalid), "--json"]).output)
    assert out["exit_code"] == 1
    assert "nope" in out["data"]["packs"][0]["problems"][0]


@pytest.mark.parametrize("arg,text", [
    ("unknown_pack", None),
    ("broken.yaml", "pack: [unclosed"),
    ("scalar.yaml", "just text"),
])
def test_cli_validate_unreadable_input_is_usage(tmp_path, arg, text):
    target = str(_write(tmp_path, arg, text)) if text is not None else arg
    result = CliRunner().invoke(main, ["rules", "validate", target, "--json"])
    assert json.loads(result.output)["exit_code"] == 2


def test_a_fixture_value_of_the_wrong_type_is_a_problem():
    problems = validate_pack(_pack(PACK.replace("{p: 1, q: 2}]}, violations: 0",
                                                "{p: lots, q: 2}]}, violations: 0")))
    assert any("positive fixture" in line and "c.p" in line and "numeric" in line
               for line in problems)
