"""Suggested rule bindings: proposed only for unambiguous roles, and never certifying."""

import json

import duckdb
import pandas as pd
import pytest
import yaml
from click.testing import CliRunner
from rules_support import support_packs  # noqa: F401

import misata
from misata.cli import main
from misata.rules.check import check
from misata.rules.model import RuleError
from misata.rules.suggest import suggest_bindings, suggest_from_path

pytestmark = pytest.mark.usefixtures("support_packs")

PAID = "insurance.paid_le_claimed"
CLAIMS = [("claim_id", "integer"), ("amount_paid", "numeric"), ("amount_claimed", "numeric")]


def _rules(suggestions, rule):
    return [s for s in suggestions if s.rule == rule]


def _claims_folder(tmp_path):
    pd.DataFrame({"claim_id": [1, 2], "policy_id": [1, 1], "amount_paid": [10.0, 300.0],
                  "amount_claimed": [20.0, 200.0]}).to_csv(tmp_path / "claims.csv", index=False)
    return tmp_path


def test_suggest_binds_only_unambiguous_roles():
    tables = {"claims": CLAIMS}
    (binding,) = _rules(suggest_bindings(tables), PAID)
    assert binding.roles == {"claims": "claims", "paid": "amount_paid", "claimed": "amount_claimed"}
    assert binding.params == {} and binding.version is None
    two = {"claims": CLAIMS + [("paid_amount", "numeric")]}
    assert not _rules(suggest_bindings(two), PAID)


def test_hints_match_the_whole_name_ignoring_case():
    upper = {"CLAIMS": [(name.upper(), kind) for name, kind in CLAIMS]}
    assert _rules(suggest_bindings(upper), PAID)
    padded = {"claims": [("claim_id", "integer"), ("amount_paid_total", "numeric"),
                         ("amount_claimed", "numeric")]}
    assert not _rules(suggest_bindings(padded), PAID)
    assert not _rules(suggest_bindings({"all_claims_2024": CLAIMS}), PAID)


def test_a_column_of_the_wrong_type_is_not_a_candidate():
    text = {"claims": [("amount_paid", "string"), ("amount_claimed", "numeric")]}
    assert not _rules(suggest_bindings(text), PAID)


def test_two_tables_matching_one_role_are_ambiguous():
    assert not _rules(suggest_bindings({"claim": CLAIMS, "claims": CLAIMS}), PAID)


def test_joins_come_from_relationships_else_one_shared_column():
    claims = [("id", "integer"), ("policy_id", "integer"), ("filed_at", "temporal")]
    policies = [("id", "integer"), ("start_date", "temporal"), ("end_date", "temporal")]
    rule = "insurance.filed_within_policy"
    tables = {"claims": claims, "policies": policies}
    (declared,) = _rules(suggest_bindings(tables, [("policies", "id", "claims", "policy_id")]), rule)
    assert declared.roles["policy"].keys == [("policy_id", "id")]
    both = {"claims": claims + [("created_at", "temporal")],
            "policies": policies + [("created_at", "temporal")]}
    assert not _rules(suggest_bindings(both), rule)  # two shared names: no single join
    shared = {"claims": [("claim_id", "integer"), ("policy_id", "integer"), ("filed_at", "temporal")],
              "policies": [("policy_id", "integer"), ("start_date", "temporal"),
                           ("end_date", "temporal")]}
    (found,) = _rules(suggest_bindings(shared), rule)
    assert found.roles["policy"].keys == [("policy_id", "policy_id")]


def test_suggestions_are_deterministic():
    tables = {"claims": CLAIMS, "policies": [("policy_id", "integer")]}
    first = [b.model_dump() for b in suggest_bindings(tables)]
    second = [b.model_dump() for b in suggest_bindings(dict(reversed(list(tables.items()))))]
    assert first == second


def test_suggest_from_a_data_folder_types_columns_as_duckdb_reads_them(tmp_path):
    (binding,) = _rules(suggest_from_path(_claims_folder(tmp_path)), PAID)
    assert binding.roles["paid"] == "amount_paid"
    assert check(tmp_path, [binding]).outcomes[0].violations == 1


def test_suggest_from_a_schema_file_uses_declared_types_and_relationships(tmp_path):
    path = tmp_path / "misata.yaml"
    path.write_text(yaml.safe_dump({
        "name": "t", "seed": 1,
        "tables": {"claims": {"rows": 5, "columns": {
            "claim_id": {"type": "int"}, "amount_paid": {"type": "float"},
            "amount_claimed": {"type": "float"}}}}}))
    assert _rules(suggest_from_path(path), PAID)


def test_suggest_from_a_missing_path_is_a_rule_error(tmp_path):
    with pytest.raises(RuleError):
        suggest_from_path(tmp_path / "nope")


def test_suggestions_never_certify(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    _claims_folder(folder)
    runner = CliRunner()
    out = runner.invoke(main, ["rules", "suggest", str(folder)]).output
    assert yaml.safe_load(out)["rules"]
    schema = misata.from_dict_schema({"claims": {"__rows__": 2, "claim_id": {
        "type": "integer", "primary_key": True}}}, seed=1)
    result = misata.attest(folder, schema, write=False)
    assert result.rules == []


def test_cli_suggest_prints_pasteable_yaml(tmp_path):
    out = CliRunner().invoke(main, ["rules", "suggest", str(_claims_folder(tmp_path))]).output
    assert out.startswith("# Suggested from column names and types. A suggestion certifies "
                          "nothing until it is in misata.yaml or a bindings file.\nrules:")
    document = yaml.safe_load(out)
    assert document["rules"][0]["rule"] == PAID
    bindings = tmp_path.parent / "suggested.yaml"
    bindings.write_text(out)
    assert check(tmp_path, bindings).outcomes[0].violations == 1


def test_cli_suggest_with_nothing_to_suggest_exits_zero(tmp_path):
    duckdb.connect(str(tmp_path / "data.duckdb")).execute("CREATE TABLE t (x VARCHAR)").close()
    result = CliRunner().invoke(main, ["rules", "suggest", str(tmp_path)])
    assert result.exit_code == 0 and yaml.safe_load(result.output) == {"rules": []}


def test_cli_suggest_envelope(tmp_path):
    result = CliRunner().invoke(main, ["rules", "suggest", str(_claims_folder(tmp_path)), "--json"])
    data = json.loads(result.output)["data"]
    assert data["suggestions"][0]["rule"] == PAID


def test_a_catch_all_hint_cannot_start_a_suggestion():
    assert not suggest_bindings({"risk_rank": [("rank", "numeric")]})
    assert not suggest_bindings({"bank": [("balance", "integer")]})
    (binding,) = [s for s in suggest_bindings({"readings": [("air_temp_k", "numeric")]})
                  if s.rule == "physical.kelvin_positive"]
    assert binding.roles == {"table": "readings", "temperature": "air_temp_k"}


@pytest.mark.parametrize("column,bound", [
    ("process_temperature_k", True), ("air_temperature_k", True), ("temp_k", True),
    ("temperature_kelvin", True), ("kelvin", True), ("revenue_k", False), ("work_k", False),
    ("temperature", False), ("k", False)])
def test_the_kelvin_hint_names_temperatures_only(column, bound):
    found = [s for s in suggest_bindings({"readings": [(column, "numeric")]})
             if s.rule == "physical.kelvin_positive"]
    assert bool(found) is bound
