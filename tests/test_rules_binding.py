"""The rules a schema binds: declared and template bindings with their joins
completed from relationships, plus the bindings its declarations imply.

Join and template bindings name the support pack's insurance rules, installed
by the ``support_packs`` fixture beside the shipped packs.
"""

import copy
from pathlib import Path

import pytest
import yaml
from rules_support import support_packs  # noqa: F401

import misata
from misata.attestation import attest
from misata.coherence import coherence_audit
from misata.feasibility import find_conflicts
from misata.rules.binding import bindings_document, bound_rules, complete_joins, implied_bindings
from misata.rules.loader import get_rule
from misata.rules.model import RuleError
from misata.schema import JoinBinding, RuleBinding

pytestmark = pytest.mark.usefixtures("support_packs")

FILED = {"claims": "claims", "filed": "filed_at", "policies": "policies",
         "start": "start_date", "end": "end_date"}
POLICY_CLAIMS_SPEC = {
    "name": "pc", "seed": 5,
    "tables": {
        "policies": {"rows": 10, "columns": {
            "policy_id": {"type": "int", "unique": True, "min": 1, "max": 10},
            "start_date": {"type": "date"}, "end_date": {"type": "date"}}},
        "claims": {"rows": 40, "columns": {
            "claim_id": {"type": "int", "unique": True, "min": 1, "max": 40},
            "policy_id": {"type": "int"}, "prior_policy_id": {"type": "int"},
            "filed_at": {"type": "date"}}}},
    "relationships": [{"parent_table": "policies", "child_table": "claims",
                       "parent_key": "policy_id", "child_key": "policy_id"}],
    "rules": [{"rule": "insurance.filed_within_policy", "roles": FILED}],
}
TWO_RELATIONSHIPS_SPEC = copy.deepcopy(POLICY_CLAIMS_SPEC)
TWO_RELATIONSHIPS_SPEC["relationships"].append(
    {"parent_table": "policies", "child_table": "claims",
     "parent_key": "policy_id", "child_key": "prior_policy_id"})

PERIODS = [f"2025-{month:02d}" for month in range(1, 7)]
STOCK_SPEC = {
    "name": "stock", "seed": 3,
    "tables": {"inventory": {"rows": 60, "columns": {
        "row_id": {"type": "integer", "primary_key": True},
        "sku": {"type": "uuid"}, "period": {"type": "string"},
        "opening_stock": {"type": "integer"}, "received": {"type": "integer"},
        "shipped": {"type": "integer"}, "closing_stock": {"type": "integer"}}}},
    "stock_flows": [{"table": "inventory", "periods": PERIODS}],
}
STOCK_ROLES = {"ledger": "inventory", "entity": "sku", "period": "period",
               "opening": "opening_stock", "closing": "closing_stock"}


def _with(spec: dict, **changes) -> dict:
    return {**copy.deepcopy(spec), **changes}


def _write(tables: dict, directory: Path) -> Path:
    for name, frame in tables.items():
        frame.to_parquet(directory / f"{name}.parquet", index=False)
    return directory


def test_join_is_completed_from_the_relationship():
    config = misata.from_dict_schema(POLICY_CLAIMS_SPEC)
    (b,) = bound_rules(config)
    assert b.roles["policy"] == JoinBinding(keys=[("policy_id", "policy_id")])
    assert b.source == "declared" and config.rules[0].roles == FILED


def test_join_is_oriented_from_its_from_table_to_its_to_table():
    spec = _with(POLICY_CLAIMS_SPEC, relationships=[
        {"parent_table": "claims", "child_table": "policies",
         "parent_key": "prior_policy_id", "child_key": "policy_id"}])
    config = misata.from_dict_schema(spec)
    rule = get_rule("insurance.filed_within_policy")
    completed = complete_joins(config, rule, config.rules[0])
    assert completed.roles["policy"] == JoinBinding(keys=[("prior_policy_id", "policy_id")])


def test_a_bound_join_is_kept_as_written():
    written = {"keys": [["prior_policy_id", "policy_id"]]}
    spec = _with(TWO_RELATIONSHIPS_SPEC, rules=[
        {"rule": "insurance.filed_within_policy", "roles": {**FILED, "policy": written}}])
    (b,) = bound_rules(misata.from_dict_schema(spec))
    assert b.roles["policy"] == JoinBinding(keys=[("prior_policy_id", "policy_id")])


def test_ambiguous_join_is_refused():
    config = misata.from_dict_schema(TWO_RELATIONSHIPS_SPEC)
    with pytest.raises(RuleError, match="claims.*policies.*'policy'"):
        bound_rules(config)


def test_a_join_with_no_relationship_is_refused():
    config = misata.from_dict_schema(_with(POLICY_CLAIMS_SPEC, relationships=[]))
    with pytest.raises(RuleError, match="no relationship.*claims.*policies"):
        bound_rules(config)


def test_feasibility_reports_an_uncompletable_join_and_accepts_a_completed_one():
    assert find_conflicts(misata.from_dict_schema(POLICY_CLAIMS_SPEC)) == []
    conflicts = find_conflicts(misata.from_dict_schema(TWO_RELATIONSHIPS_SPEC))
    assert [c.kind for c in conflicts] == ["rule_role_unbound"]
    assert "claims" in conflicts[0].arithmetic and "policies" in conflicts[0].arithmetic


def test_stock_flow_implies_opening_equals_prior_closing():
    (b,) = bound_rules(misata.from_dict_schema(STOCK_SPEC))
    assert (b.rule, b.source) == ("accounting.opening_equals_prior_closing", "implied")
    assert b.roles == STOCK_ROLES


def test_implied_bindings_are_computed_never_stored():
    config = misata.from_dict_schema(STOCK_SPEC)
    assert config.rules == [] and len(implied_bindings(config)) == 1
    assert find_conflicts(config) == []


def test_periods_whose_values_sort_out_of_order_imply_nothing():
    months = ["Jan", "Feb", "Mar"]
    config = misata.from_dict_schema(_with(STOCK_SPEC, stock_flows=[
        {"table": "inventory", "periods": months}]))
    assert implied_bindings(config) == []
    numbered = misata.from_dict_schema(_with(STOCK_SPEC, stock_flows=[
        {"table": "inventory", "periods": ["9", "10", "11"]}]))
    assert implied_bindings(numbered) == []


def test_declared_binding_suppresses_the_same_implied_one():
    spec = _with(STOCK_SPEC, rules=[
        {"rule": "accounting.opening_equals_prior_closing", "roles": STOCK_ROLES}])
    bindings = bound_rules(misata.from_dict_schema(spec))
    assert len(bindings) == 1 and bindings[0].source == "declared"


def test_declared_bindings_come_before_implied_ones():
    spec = _with(STOCK_SPEC, rules=[{"rule": "accounting.journal_balanced", "roles": {
        "lines": "inventory", "entry": "sku", "debit": "received", "credit": "shipped"}}])
    bindings = bound_rules(misata.from_dict_schema(spec))
    assert [(b.rule, b.source) for b in bindings] == [
        ("accounting.journal_balanced", "declared"),
        ("accounting.opening_equals_prior_closing", "implied")]


def test_attest_certifies_implied_rules(tmp_path):
    config = misata.from_dict_schema(STOCK_SPEC)
    tables = misata.generate_from_schema(config)
    result = attest(_write(tables, tmp_path), config)
    assert [r["rule"] for r in result.rules] == ["accounting.opening_equals_prior_closing"]
    assert result.rules[0]["status"] == "passed" and result.rules[0]["source"] == "implied"
    assert result.passed


def test_attest_certifies_a_completed_join(tmp_path):
    config = misata.from_dict_schema(POLICY_CLAIMS_SPEC)
    tables = misata.generate_from_schema(config)
    (entry,) = attest(_write(tables, tmp_path), config, write=False).rules
    assert entry["rule"] == "insurance.filed_within_policy"
    assert entry["status"] in ("passed", "failed") and entry["exercised"]["passed"]


def test_coherence_audits_implied_rules():
    config = misata.from_dict_schema(STOCK_SPEC)
    tables = misata.generate_from_schema(config)
    assert not [f for f in coherence_audit(tables, schema=config).findings
                if f.kind == "domain_rule_violation"]
    broken = {name: frame.copy() for name, frame in tables.items()}
    inventory = broken["inventory"].sort_values(["sku", "period"])
    broken["inventory"].loc[inventory.index[1], "opening_stock"] += 7
    findings = [f for f in coherence_audit(broken, schema=config).findings
                if f.kind == "domain_rule_violation"]
    assert [f.table for f in findings] == ["inventory"]


def test_bindings_document_round_trips():
    spec = _with(STOCK_SPEC, rules=[{"rule": "accounting.journal_balanced", "roles": {
        "lines": "inventory", "entry": "sku", "debit": "received", "credit": "shipped"}}])
    completed = bound_rules(misata.from_dict_schema(spec)) + bound_rules(
        misata.from_dict_schema(POLICY_CLAIMS_SPEC))
    document = bindings_document(completed)
    assert yaml.safe_load(yaml.safe_dump(document)) == document
    assert all("source" not in entry for entry in document["rules"])
    assert document["rules"][2]["roles"]["policy"] == {"keys": [["policy_id", "policy_id"]]}
    rebuilt = [RuleBinding(**entry) for entry in document["rules"]]
    assert ([b.model_dump(exclude={"source"}) for b in rebuilt]
            == [b.model_dump(exclude={"source"}) for b in completed])


def test_a_lenient_audit_keeps_every_binding_that_can_run():
    spec = _with(TWO_RELATIONSHIPS_SPEC, stock_flows=STOCK_SPEC["stock_flows"],
                 tables={**TWO_RELATIONSHIPS_SPEC["tables"], **STOCK_SPEC["tables"]})
    config = misata.from_dict_schema(spec)
    with pytest.raises(RuleError):
        bound_rules(config)
    assert [b.source for b in bound_rules(config, strict=False)] == ["implied"]
