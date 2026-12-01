"""Rule bindings in a Misata schema: parsed, linted, refused when they cannot hold, audited.

Bindings name the shipped insurance rules.
"""

import copy

import pandas as pd
import pytest
import yaml
from rules_support import packs_dir  # noqa: F401

import misata
from misata.coherence import coherence_audit
from misata.errors import SchemaValidationError
from misata.feasibility import InfeasibleSchema, find_conflicts
from misata.schema import JoinBinding, RuleBinding
from misata.yaml_schema import load_yaml_schema, save_yaml_schema

ROLES = {"claims": "claims", "paid": "amount_paid", "claimed": "amount_claimed"}
SPEC = {"name": "r", "seed": 3, "tables": {"claims": {"rows": 50, "columns": {
    "claim_id": {"type": "int", "unique": True, "min": 1, "max": 50},
    "amount_claimed": {"type": "float", "min": 100, "max": 900, "decimals": 2},
    "amount_paid": {"type": "float", "min": 0, "max": 90, "decimals": 2}}}},
    "rules": [{"rule": "insurance.paid_le_claimed", "roles": ROLES}]}

TELEMETRY = {"name": "t", "seed": 3, "tables": {"telemetry": {"rows": 20, "columns": {
    "reading_id": {"type": "int", "unique": True, "min": 1, "max": 20},
    "state": {"type": "categorical", "choices": ["running", "idle"]},
    "current_a": {"type": "float", "min": 1, "max": 9},
    "rpm": {"type": "float", "min": 100, "max": 900}}}}}
RUNNING = {"rule": "physical.running_draws_power", "roles": {
    "table": "telemetry", "state": "state", "current": "current_a", "speed": "rpm"}}

DERIVED_PACK = """\
pack: derived
description: A rule whose checked value no enforce entry writes.
rules:
  - id: derived.balance_matches
    version: 1
    title: A balance equals its amount
    statement: Every row's balance equals its amount.
    roles:
      rows: {kind: table}
      amount: {kind: column, table: rows, type: numeric}
      balance: {kind: column, table: rows, type: numeric}
    requires_formula: [balance]
    violations: SELECT COUNT(*) FROM {rows} WHERE {balance} <> {amount}
    fixtures:
      positive:
        roles: {rows: r, amount: a, balance: b}
        tables: {r: [{a: 1.0, b: 1.0}]}
        violations: 0
      negative:
        roles: {rows: r, amount: a, balance: b}
        tables: {r: [{a: 1.0, b: 2.0}]}
        violations: 1
"""


def _with_rules(spec: dict, *bindings: dict) -> dict:
    return {**copy.deepcopy(spec), "rules": list(bindings)}


def _kinds(spec: dict) -> list:
    return [c.kind for c in find_conflicts(misata.compat.from_dict_schema(spec))]


def test_rules_survive_the_dict_and_yaml_paths(tmp_path):
    config = misata.compat.from_dict_schema(SPEC)
    assert config.rules == [RuleBinding(rule="insurance.paid_le_claimed", roles=ROLES)]
    path = save_yaml_schema(config, tmp_path / "m.yaml")
    assert yaml.safe_load(path.read_text())["rules"] == SPEC["rules"]
    assert load_yaml_schema(path).rules == config.rules


def test_a_join_binding_and_its_source_round_trip(tmp_path):
    binding = {"rule": "insurance.filed_within_policy", "version": 1, "source": "template",
               "roles": {"claims": "claims", "filed": "filed_at", "policies": "policies",
                         "start": "start_date", "end": "end_date",
                         "policy": {"keys": [["policy_id", "policy_id"]]}}}
    config = misata.compat.from_dict_schema(_with_rules(SPEC, binding))
    assert config.rules[0].roles["policy"] == JoinBinding(keys=[("policy_id", "policy_id")])
    path = save_yaml_schema(config, tmp_path / "m.yaml")
    assert yaml.safe_load(path.read_text())["rules"] == [binding]
    assert load_yaml_schema(path).rules == config.rules


def test_the_dunder_spelling_is_accepted():
    flat = {"claims": {"__rows__": 5, "amount_paid": {"type": "float"},
                       "amount_claimed": {"type": "float"}},
            "__rules__": SPEC["rules"]}
    assert misata.compat.from_dict_schema(flat).rules[0].roles == ROLES


def test_rules_key_lints_clean():
    jsonschema = pytest.importorskip("jsonschema")
    validator = jsonschema.Draft202012Validator(misata.experimental.json_schema())
    assert list(validator.iter_errors(SPEC)) == []
    join = {"rule": "insurance.filed_within_policy", "source": "template",
            "roles": {"policy": {"keys": [["policy_id", "policy_id"]]}}}
    assert list(validator.iter_errors(_with_rules(SPEC, join))) == []


@pytest.mark.parametrize("binding", [
    {"roles": ROLES},
    {"rule": "Insurance.paid", "roles": ROLES},
    {"rule": "insurance.paid_le_claimed", "version": 0},
    {"rule": "insurance.paid_le_claimed", "source": "implied"},
    {"rule": "insurance.paid_le_claimed", "on": True},
    {"rule": "insurance.paid_le_claimed", "roles": {"policy": {"keys": [["policy_id"]]}}},
])
def test_the_published_schema_refuses_a_malformed_binding(binding):
    jsonschema = pytest.importorskip("jsonschema")
    validator = jsonschema.Draft202012Validator(misata.experimental.json_schema())
    assert list(validator.iter_errors(_with_rules(SPEC, binding)))


def test_a_malformed_binding_is_refused_not_skipped():
    with pytest.raises(SchemaValidationError, match="'role'; did you mean 'roles'"):
        misata.compat.from_dict_schema(_with_rules(SPEC, {"rule": "insurance.paid_le_claimed",
                                                          "role": ROLES}))


def test_a_malformed_binding_in_yaml_is_refused(tmp_path):
    path = tmp_path / "m.yaml"
    path.write_text(yaml.safe_dump(_with_rules(SPEC, {"rule": "insurance.paid_le_claimed",
                                                      "role": ROLES})))
    with pytest.raises(SchemaValidationError, match="m.yaml: rules\\[0\\]: unknown key 'role'"):
        load_yaml_schema(path)


def test_a_valid_binding_generates_and_audits_clean():
    config = misata.compat.from_dict_schema(SPEC)
    assert find_conflicts(config) == []
    tables = misata.generate_from_schema(config)
    findings = coherence_audit(tables, schema=config).findings
    assert [f for f in findings if f.kind == "domain_rule_violation"] == []


def test_unknown_rule_is_refused_by_name():
    bad = _with_rules(SPEC, {"rule": "insurance.nope", "roles": {}})
    with pytest.raises(InfeasibleSchema) as e:
        misata.generate_from_schema(misata.compat.from_dict_schema(bad))
    conflict = e.value.conflicts[0]
    assert conflict.kind == "rule_unknown" and "insurance.nope" in str(e.value)
    assert conflict.declarations == ["rules: insurance.nope"]


def test_binding_version_mismatch_is_refused():
    bad = _with_rules(SPEC, {**SPEC["rules"][0], "version": 2})
    conflicts = find_conflicts(misata.compat.from_dict_schema(bad))
    assert [c.kind for c in conflicts] == ["rule_version_mismatch"]
    assert "version 2" in conflicts[0].arithmetic and "version 1" in conflicts[0].arithmetic
    assert conflicts[0].where == "claims"


def test_role_bound_to_a_missing_column_is_refused():
    bad = _with_rules(SPEC, {"rule": "insurance.paid_le_claimed",
                             "roles": {**ROLES, "paid": "amount_payd"}})
    conflicts = find_conflicts(misata.compat.from_dict_schema(bad))
    assert [c.kind for c in conflicts] == ["rule_role_unbound"]
    assert conflicts[0].where == "claims"
    assert conflicts[0].declarations == ["rules: insurance.paid_le_claimed@1"]
    assert "amount_payd" in conflicts[0].arithmetic


@pytest.mark.parametrize("roles, named", [
    ({"claims": "claims", "paid": "amount_paid"}, "claimed"),
    ({**ROLES, "claims": "claim"}, "claim"),
    ({**ROLES, "extra": "amount_paid"}, "extra"),
    ({**ROLES, "paid": {"keys": [["amount_paid", "amount_paid"]]}}, "paid"),
])
def test_every_role_must_be_bound_to_something_the_schema_has(roles, named):
    bad = _with_rules(SPEC, {"rule": "insurance.paid_le_claimed", "roles": roles})
    conflicts = find_conflicts(misata.compat.from_dict_schema(bad))
    assert [c.kind for c in conflicts] == ["rule_role_unbound"]
    assert named in conflicts[0].arithmetic


def test_a_join_role_names_columns_both_tables_have():
    spec = copy.deepcopy(SPEC)
    spec["tables"]["claims"]["columns"].update(
        policy_id={"type": "int", "min": 1, "max": 5}, filed_at={"type": "date"})
    spec["tables"]["policies"] = {"rows": 5, "columns": {
        "policy_id": {"type": "int", "unique": True, "min": 1, "max": 5},
        "start_date": {"type": "date"}, "end_date": {"type": "date"}}}
    spec["relationships"] = [{"parent_table": "policies", "child_table": "claims",
                              "parent_key": "policy_id", "child_key": "policy_id"}]
    roles = {"claims": "claims", "filed": "filed_at", "policies": "policies",
             "start": "start_date", "end": "end_date",
             "policy": {"keys": [["policy_id", "policy_ref"]]}}
    binding = {"rule": "insurance.filed_within_policy", "roles": roles}
    conflicts = find_conflicts(misata.compat.from_dict_schema(_with_rules(spec, binding)))
    assert [c.kind for c in conflicts] == ["rule_role_unbound"]
    assert "policies.policy_ref" in conflicts[0].arithmetic

    roles["policy"] = {"keys": [["policy_id", "policy_id"]]}
    assert _kinds(_with_rules(spec, binding)) == []


def test_a_param_the_rule_refuses_is_refused():
    assert _kinds(_with_rules(TELEMETRY, RUNNING)) == ["rule_unenforceable"]
    bad = _with_rules(TELEMETRY, {**RUNNING, "params": {"running_values": "running"}})
    conflicts = find_conflicts(misata.compat.from_dict_schema(bad))
    assert [c.kind for c in conflicts] == ["rule_param_invalid"]
    assert "running_values" in conflicts[0].arithmetic
    assert _kinds(_with_rules(TELEMETRY, {**RUNNING, "params": {"speed": 1}})) == [
        "rule_param_invalid"]


def test_a_derived_role_requires_a_formula(packs_dir):  # noqa: F811
    (packs_dir / "derived.yaml").write_text(DERIVED_PACK)
    from misata.rules import loader
    loader.builtin_packs.cache_clear()
    spec = {"name": "d", "seed": 1, "tables": {"rows": {"rows": 5, "columns": {
        "amount": {"type": "float", "min": 1, "max": 9},
        "balance": {"type": "float", "min": 1, "max": 9}}}},
        "rules": [{"rule": "derived.balance_matches",
                   "roles": {"rows": "rows", "amount": "amount", "balance": "balance"}}]}
    conflicts = find_conflicts(misata.compat.from_dict_schema(spec))
    assert [c.kind for c in conflicts] == ["rule_role_unbound"]
    assert "formula" in conflicts[0].remedy and "rows.balance" in conflicts[0].remedy

    spec["tables"]["rows"]["columns"]["balance"] = {"type": "float", "formula": "amount"}
    assert _kinds(spec) == ["rule_unenforceable"]


def test_coherence_audit_reports_a_violated_rule():
    config = misata.compat.from_dict_schema(SPEC)
    tables = {"claims": pd.DataFrame({"claim_id": [1, 2, 3],
                                      "amount_claimed": [100.0, 200.0, 300.0],
                                      "amount_paid": [50.0, 250.0, 300.0]})}
    found = [f for f in coherence_audit(tables, schema=config).findings
             if f.kind == "domain_rule_violation"]
    assert len(found) == 1
    finding = found[0]
    assert (finding.severity, finding.table, finding.rows_affected) == ("high", "claims", 1)
    assert "insurance.paid_le_claimed@1" in finding.message


def test_coherence_audit_is_silent_on_a_rule_it_cannot_run():
    config = misata.compat.from_dict_schema(_with_rules(SPEC, {"rule": "insurance.nope", "roles": {}}))
    tables = {"claims": pd.DataFrame({"amount_claimed": [1.0], "amount_paid": [2.0]})}
    assert not [f for f in coherence_audit(tables, schema=config).findings
                if f.kind == "domain_rule_violation"]


def test_an_implied_binding_cannot_be_declared_in_a_dict():
    implied = {**SPEC["rules"][0], "source": "implied"}
    with pytest.warns(Warning, match="implied bindings are computed, not declared"):
        config = misata.compat.from_dict_schema(_with_rules(SPEC, implied))
    conflicts = find_conflicts(config)
    assert [c.kind for c in conflicts] == ["declaration_rejected"]
    assert "implied bindings are computed, not declared" in conflicts[0].arithmetic


def test_an_implied_binding_cannot_be_declared_in_yaml(tmp_path):
    path = tmp_path / "m.yaml"
    path.write_text(yaml.safe_dump(_with_rules(SPEC, {**SPEC["rules"][0], "source": "implied"})))
    with pytest.raises(ValueError, match="implied bindings are computed, not declared"):
        load_yaml_schema(path)


def test_a_computed_binding_may_still_be_implied():
    assert RuleBinding(rule="insurance.paid_le_claimed", source="implied").source == "implied"


def test_an_implied_binding_cannot_be_built_into_a_schema():
    from pydantic import ValidationError

    from misata.schema import Column, SchemaConfig, Table

    implied = RuleBinding(rule="insurance.paid_le_claimed", roles=ROLES, source="implied")
    parts = {"name": "r", "tables": [Table(name="claims", row_count=2)],
             "columns": {"claims": [Column(name="amount_paid", type="float")]}}
    with pytest.raises(ValidationError, match="implied bindings are computed, not declared"):
        SchemaConfig(**parts, rules=[implied])
    with pytest.raises(ValidationError, match="implied bindings are computed, not declared"):
        SchemaConfig(**parts, rules=[{"rule": "insurance.paid_le_claimed", "source": "implied"}])
    declared = SchemaConfig(**parts, rules=[{"rule": "insurance.paid_le_claimed", "roles": ROLES}])
    assert declared.rules[0].source == "declared"


@pytest.mark.parametrize("smuggle", ["model_copy", "append"])
def test_an_implied_binding_added_after_validation_is_refused(smuggle):
    from misata.rules.enforce import compile_rules

    config = misata.compat.from_dict_schema(SPEC)
    implied = RuleBinding(rule="insurance.paid_le_claimed", roles=ROLES, source="implied")
    if smuggle == "model_copy":
        config = config.model_copy(update={"rules": [implied]})
    else:
        config.rules.append(implied)
    conflicts = compile_rules(config).conflicts
    assert [c.kind for c in conflicts] == ["rule_source_implied"]
    assert "computed, not declared" in conflicts[0].arithmetic
    with pytest.raises(InfeasibleSchema, match="rule_source_implied|computed, not declared"):
        misata.generate_from_schema(config, seed=1)


SIGN_ROLES = {"transactions": "transactions", "amount": "amount", "signed": "signed_amount",
              "direction": "direction", "category": "category", "accounts": "accounts",
              "side": "account_side"}
SIGN_SPEC = {
    "name": "sides", "seed": 4,
    "tables": {
        "accounts": {"rows": 10, "columns": {
            "account_id": {"type": "int", "unique": True, "min": 1, "max": 10},
            "account_side": {"type": "categorical", "choices": ["deposit"]}}},
        "transactions": {"rows": 80, "columns": {
            "transaction_id": {"type": "int", "unique": True, "min": 1, "max": 80},
            "account_id": {"type": "foreign_key"},
            "category": {"type": "categorical", "choices": ["salary", "groceries"]},
            "direction": {"type": "categorical", "choices": ["credit", "debit"]},
            "amount": {"type": "float", "min": 1, "max": 90, "decimals": 2},
            "signed_amount": {"type": "float", "min": -90, "max": 90}}}},
    "relationships": [{"parent_table": "accounts", "child_table": "transactions",
                       "parent_key": "account_id", "child_key": "account_id"}],
    "rules": [{"rule": "banking.sign_matches_side", "roles": SIGN_ROLES,
               "params": {"credit_categories": ["salary"]}}],
}


def test_banking_sign_precondition_is_named():
    conflicts = find_conflicts(misata.compat.from_dict_schema(SIGN_SPEC))
    assert [c.kind for c in conflicts] == ["rule_role_unbound"]
    assert "formula" in conflicts[0].remedy
    assert "transactions.signed_amount" in conflicts[0].remedy


def test_a_signed_formula_lets_the_sign_rule_hold(tmp_path):
    spec = copy.deepcopy(SIGN_SPEC)
    spec["tables"]["transactions"]["columns"]["signed_amount"] = {
        "type": "float", "formula": "where(direction == 'credit', amount, -amount)"}
    config = misata.compat.from_dict_schema(spec)
    assert find_conflicts(config) == []
    tables = misata.generate_from_schema(config)
    salary = tables["transactions"]["category"] == "salary"
    assert (tables["transactions"].loc[salary, "direction"] == "credit").all()
    assert (tables["transactions"].loc[~salary, "direction"] == "debit").all()
    for name, frame in tables.items():
        frame.to_csv(tmp_path / f"{name}.csv", index=False)
    from misata.attestation import attest
    result = attest(tmp_path, config)
    assert result.passed, result.summary()
    assert [r["status"] for r in result.rules] == ["passed"]


def _signed_spec(**category) -> dict:
    spec = copy.deepcopy(SIGN_SPEC)
    columns = spec["tables"]["transactions"]["columns"]
    columns["signed_amount"] = {
        "type": "float", "formula": "where(direction == 'credit', amount, -amount)"}
    columns["category"].update(category)
    return spec


def test_an_uncategorised_transaction_makes_no_direction_claim(tmp_path):
    from misata.attestation import attest

    config = misata.compat.from_dict_schema(_signed_spec(nullable=True, null_rate=0.2))
    tables = misata.generate_from_schema(config)
    transactions = tables["transactions"]
    assert transactions["category"].isna().sum() > 0
    for name, frame in tables.items():
        frame.to_csv(tmp_path / f"{name}.csv", index=False)
    result = attest(tmp_path, config)
    assert result.passed, result.summary()
    (entry,) = result.rules
    assert entry["exercised"]["observed"] == str(int(transactions["category"].notna().sum()))

    categorised = transactions.index[transactions["category"].notna()][0]
    transactions.loc[categorised, "signed_amount"] *= -1
    transactions.to_csv(tmp_path / "transactions.csv", index=False)
    failed = attest(tmp_path, config, write=False)
    assert [r["status"] for r in failed.rules] == ["failed"]
