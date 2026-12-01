"""Bound rules compile into the declarations that make them hold.

A declared or template binding compiles each of its rule's ``enforce``
entries into a schema declaration before generation; a rule that cannot be
compiled is refused by name. Implied bindings are never compiled and never
refuse.
"""

import copy
import json
import warnings

import pytest
from click.testing import CliRunner

import misata
from misata.attestation import attest, derive_invariants
from misata.coherence import _detect_domain_rule_violation
from misata.feasibility import InfeasibleSchema, find_conflicts
from misata.rules.enforce import (
    COMPILERS,
    EnforcementConflict,
    compile_rules,
    enforce_rules,
    render_enforce_spec,
)
from misata.rules.loader import get_rule
from misata.rules.model import RuleError
from misata.schema import Constraint, JoinBinding, RuleBinding
from chunking_support import chunked

ROLES = {"claims": "claims", "paid": "amount_paid", "claimed": "amount_claimed"}
SPEC = {"name": "r", "seed": 3, "tables": {"claims": {"rows": 50, "columns": {
    "claim_id": {"type": "int", "unique": True, "min": 1, "max": 50},
    "amount_claimed": {"type": "float", "min": 100, "max": 900, "decimals": 2},
    "amount_paid": {"type": "float", "min": 0, "max": 90, "decimals": 2}}}},
    "rules": [{"rule": "insurance.paid_le_claimed", "roles": ROLES}]}
CAP = "claims: inequality amount_paid <= amount_claimed (cap)"

TELEMETRY = {"name": "t", "seed": 3, "tables": {"telemetry": {"rows": 20, "columns": {
    "reading_id": {"type": "int", "unique": True, "min": 1, "max": 20},
    "state": {"type": "categorical", "choices": ["running", "idle"]},
    "current_a": {"type": "float", "min": 1, "max": 9},
    "rpm": {"type": "float", "min": 100, "max": 900}}}}}
RUNNING = {"rule": "physical.running_draws_power", "roles": {
    "table": "telemetry", "state": "state", "current": "current_a", "speed": "rpm"}}

FILED = {"claims": "claims", "filed": "filed_at", "policies": "policies",
         "start": "start_date", "end": "end_date"}
POLICY_CLAIMS_SPEC = {
    "name": "pc", "seed": 5,
    "tables": {
        "policies": {"rows": 10, "columns": {
            "policy_id": {"type": "int", "unique": True, "min": 1, "max": 10},
            "start_date": {"type": "date", "start": "2024-01-01", "end": "2024-03-01"},
            "end_date": {"type": "date", "start": "2024-09-01", "end": "2024-12-31"}}},
        "claims": {"rows": 40, "columns": {
            "claim_id": {"type": "int", "unique": True, "min": 1, "max": 40},
            "policy_id": {"type": "int"},
            "filed_at": {"type": "date", "start": "2023-01-01", "end": "2025-12-31"}}}},
    "relationships": [{"parent_table": "policies", "child_table": "claims",
                       "parent_key": "policy_id", "child_key": "policy_id"}],
    "rules": [{"rule": "insurance.filed_within_policy", "roles": FILED}],
}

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

STATEMENT_ROLES = {"statements": "statements", "entity": "account_id", "period": "period",
                   "credits": "credits", "debits": "debits", "postings": "postings",
                   "posting_entity": "account_id", "posting_time": "posted_at",
                   "posting_amount": "signed_amount"}
OPENING_ROLES = {"statements": "statements", "entity": "account_id", "period": "period",
                 "opening": "opening_balance", "accounts": "accounts",
                 "account_opening": "opening_balance"}


def _with(spec: dict, **changes) -> dict:
    return {**copy.deepcopy(spec), **changes}


def _with_paid_range(spec: dict, low: float, high: float) -> dict:
    out = copy.deepcopy(spec)
    out["tables"]["claims"]["columns"]["amount_paid"].update(min=low, max=high)
    return out


def _write(tables: dict, directory):
    for name, frame in tables.items():
        frame.to_parquet(directory / f"{name}.parquet", index=False)
    return directory


# --------------------------------------------------------------------------- #
# Compiling
# --------------------------------------------------------------------------- #

def test_binding_compiles_to_a_constraint_and_holds():
    config = misata.compat.from_dict_schema(SPEC)
    comp = compile_rules(config)
    assert comp.rules[0].added == (CAP,)
    assert comp.conflicts == ()
    (constraint,) = comp.schema.tables[0].constraints
    assert constraint == Constraint(name="rule:insurance.paid_le_claimed", type="inequality",
                                    column_a="amount_paid", operator="<=",
                                    column_b="amount_claimed", action="cap")
    tight = misata.compat.from_dict_schema(_with_paid_range(SPEC, 0, 5000))
    tables = misata.generate_from_schema(tight)
    assert (tables["claims"]["amount_paid"] > tables["claims"]["amount_claimed"]).sum() == 0


def test_without_the_binding_the_tight_range_breaks_the_rule():
    loose = _with_paid_range(SPEC, 0, 5000)
    loose.pop("rules")
    tables = misata.generate_from_schema(misata.compat.from_dict_schema(loose))
    assert (tables["claims"]["amount_paid"] > tables["claims"]["amount_claimed"]).sum() > 0


def test_compile_is_idempotent_and_pure():
    config = misata.compat.from_dict_schema(SPEC)
    once = compile_rules(config).schema
    assert config.tables[0].constraints == []
    again = compile_rules(once)
    assert again.rules[0].satisfied == (CAP,) and not again.rules[0].added
    assert again.schema.tables[0].constraints == once.tables[0].constraints


def test_an_equal_constraint_under_another_name_is_already_declared():
    config = misata.compat.from_dict_schema(SPEC)
    config.tables[0].constraints.append(Constraint(
        name="paid_cap", type="inequality", column_a="amount_paid", operator="<=",
        column_b="amount_claimed", action="cap"))
    comp = compile_rules(config)
    assert comp.rules[0].satisfied == (CAP,)
    assert [c.name for c in comp.schema.tables[0].constraints] == ["paid_cap"]


def test_enforce_rules_returns_the_compiled_schema():
    config = misata.compat.from_dict_schema(SPEC)
    assert enforce_rules(config).tables[0].constraints[0].name == "rule:insurance.paid_le_claimed"


def test_a_schema_without_bindings_compiles_to_itself():
    config = misata.compat.from_dict_schema(STOCK_SPEC)
    comp = compile_rules(config)
    assert comp.rules == () and comp.conflicts == ()
    assert comp.schema == config and comp.schema is not config


def test_every_engine_compiler_is_registered():
    assert {"constraint", "relationship", "lifecycle", "stock_flow",
            "sensor_bound"} <= set(COMPILERS)


# --------------------------------------------------------------------------- #
# Refusing what cannot hold
# --------------------------------------------------------------------------- #

def test_unenforceable_rule_is_refused_by_name():
    spec = _with(TELEMETRY, rules=[RUNNING])
    with pytest.raises(InfeasibleSchema) as e:
        misata.generate_from_schema(misata.compat.from_dict_schema(spec))
    conflict = e.value.conflicts[0]
    assert conflict.kind == "rule_unenforceable"
    assert "physical.running_draws_power@1" in conflict.arithmetic
    assert "misata check" in conflict.remedy
    assert conflict.where == "telemetry"
    assert conflict.declarations == ["rules: physical.running_draws_power@1"]


def test_an_entry_kind_without_a_compiler_is_refused(monkeypatch):
    monkeypatch.delitem(COMPILERS, "constraint")
    conflicts = find_conflicts(misata.compat.from_dict_schema(SPEC))
    assert [c.kind for c in conflicts] == ["rule_unenforceable"]
    assert "insurance.paid_le_claimed@1" in conflicts[0].arithmetic
    assert "constraint" in conflicts[0].arithmetic


def test_unenforceable_rule_is_refused_before_generation():
    spec = _with(TELEMETRY, rules=[RUNNING])
    config = misata.compat.from_dict_schema(spec)
    with pytest.raises(InfeasibleSchema):
        enforce_rules(config)
    assert [c.kind for c in find_conflicts(config)] == ["rule_unenforceable"]


def test_relationship_fields_are_set_from_the_binding():
    config = misata.compat.from_dict_schema(POLICY_CLAIMS_SPEC)
    comp = compile_rules(config)
    assert comp.conflicts == ()
    (rel,) = comp.schema.relationships
    assert (rel.parent_time, rel.parent_end, rel.child_time) == (
        "start_date", "end_date", "filed_at")
    assert comp.rules[0].added == (("claims: relationship policies -> claims "
                                     "parent_time=start_date, parent_end=end_date, "
                                     "child_time=filed_at"),)
    assert config.relationships[0].parent_time is None
    assert compile_rules(comp.schema).rules[0].satisfied == comp.rules[0].added


def test_a_compiled_relationship_holds_in_the_rows():
    config = misata.compat.from_dict_schema(POLICY_CLAIMS_SPEC)
    tables = misata.generate_from_schema(config)
    joined = tables["claims"].merge(tables["policies"], on="policy_id")
    assert ((joined["filed_at"] < joined["start_date"])
            | (joined["filed_at"] > joined["end_date"])).sum() == 0


def test_conflicting_relationship_field_is_refused():
    spec = copy.deepcopy(POLICY_CLAIMS_SPEC)
    spec["tables"]["policies"]["columns"]["expires_at"] = {"type": "date"}
    spec["relationships"][0].update(parent_time="start_date", parent_end="end_date",
                                    child_time="filed_at")
    spec["rules"][0]["roles"] = {**FILED, "end": "expires_at"}
    conflicts = find_conflicts(misata.compat.from_dict_schema(spec))
    assert [c.kind for c in conflicts] == ["rule_enforcement_conflict"]
    assert conflicts[0].where == "claims"
    assert "parent_end" in conflicts[0].arithmetic and "expires_at" in conflicts[0].arithmetic
    assert "end_date" in conflicts[0].arithmetic


def test_a_missing_relationship_is_unenforceable():
    spec = copy.deepcopy(POLICY_CLAIMS_SPEC)
    spec["relationships"] = []
    spec["rules"][0]["roles"] = {**FILED, "policy": {"keys": [["policy_id", "policy_id"]]}}
    conflicts = find_conflicts(misata.compat.from_dict_schema(spec))
    assert [c.kind for c in conflicts] == ["rule_unenforceable"]
    assert "no relationship" in conflicts[0].arithmetic


def test_a_binding_feasibility_refuses_is_not_compiled_twice():
    spec = _with(SPEC, rules=[{"rule": "insurance.paid_le_claimed",
                               "roles": {**ROLES, "paid": "amount_payd"}}])
    config = misata.compat.from_dict_schema(spec)
    assert compile_rules(config).rules == ()
    assert [c.kind for c in find_conflicts(config)] == ["rule_role_unbound"]


def test_a_non_strict_simulator_warns_about_each_rule_it_cannot_enforce():
    from misata.exceptions import ConformanceWarning
    from misata.simulator import DataSimulator

    config = misata.compat.from_dict_schema(_with(TELEMETRY, rules=[RUNNING]))
    with pytest.warns(ConformanceWarning, match=r"physical\.running_draws_power@1") as caught:
        simulator = DataSimulator(config, strict=False)
    (warning,) = [w for w in caught if "running_draws_power" in str(w.message)]
    assert "misata check" in str(warning.message)
    assert simulator.config.tables[0].constraints == []
    tables = dict(simulator.generate_all())
    assert len(tables["telemetry"]) == 20


def test_strict_generation_names_every_conflict_at_once():
    spec = _with(TELEMETRY, rules=[RUNNING])
    spec["tables"]["telemetry"]["columns"]["reading_id"].update(max=5)
    with pytest.raises(InfeasibleSchema) as e:
        misata.generate_from_schema(misata.compat.from_dict_schema(spec))
    kinds = [c.kind for c in e.value.conflicts]
    assert "unique_range_too_narrow" in kinds and "rule_unenforceable" in kinds


# --------------------------------------------------------------------------- #
# Stock flows and lifecycles
# --------------------------------------------------------------------------- #

def test_a_declared_stock_flow_satisfies_the_rule():
    spec = _with(STOCK_SPEC, rules=[
        {"rule": "accounting.opening_equals_prior_closing", "roles": STOCK_ROLES}])
    comp = compile_rules(misata.compat.from_dict_schema(spec))
    assert comp.conflicts == ()
    assert comp.rules[0].satisfied == (("inventory: stock_flow sku_column=sku, "
                                         "period_column=period, open_column=opening_stock, "
                                         "close_column=closing_stock"),)


def test_a_stock_flow_on_other_columns_conflicts():
    spec = copy.deepcopy(STOCK_SPEC)
    spec["tables"]["inventory"]["columns"]["start_stock"] = {"type": "integer"}
    spec["rules"] = [{"rule": "accounting.opening_equals_prior_closing",
                      "roles": {**STOCK_ROLES, "opening": "start_stock"}}]
    conflicts = find_conflicts(misata.compat.from_dict_schema(spec))
    assert [c.kind for c in conflicts] == ["rule_enforcement_conflict"]
    assert "open_column" in conflicts[0].arithmetic


def test_a_stock_flow_without_periods_cannot_be_added():
    spec = copy.deepcopy(STOCK_SPEC)
    spec.pop("stock_flows")
    spec["rules"] = [{"rule": "accounting.opening_equals_prior_closing", "roles": STOCK_ROLES}]
    conflicts = find_conflicts(misata.compat.from_dict_schema(spec))
    assert [c.kind for c in conflicts] == ["rule_unenforceable"]
    assert "periods" in conflicts[0].arithmetic


def test_lifecycle_entries_add_then_match(monkeypatch):
    from misata.rules.enforce import _compile_lifecycle

    config = misata.compat.from_dict_schema(TELEMETRY)
    spec = {"name": "rule:demo.states", "table": "telemetry", "state_column": "state",
            "initial": "idle", "states": [{"name": "idle"}, {"name": "running"}],
            "transitions": [["idle", "running"]]}
    assert _compile_lifecycle(config, copy.deepcopy(spec)) == (
        "added", ("telemetry: lifecycle state_column=state, initial=idle, "
                  "states=[{name: idle}, {name: running}], transitions=[[idle, running]]"))
    assert config.lifecycles[0].transitions == [("idle", "running")]
    assert _compile_lifecycle(config, copy.deepcopy(spec))[0] == "satisfied"
    with pytest.raises(EnforcementConflict) as e:
        _compile_lifecycle(config, {**spec, "initial": "running"})
    assert e.value.kind == "rule_enforcement_conflict" and "initial" in e.value.arithmetic


# --------------------------------------------------------------------------- #
# Rendering enforce entries
# --------------------------------------------------------------------------- #

def test_param_placeholders_become_their_values():
    rule = get_rule("accounting.statement_totals_match")
    binding = RuleBinding(rule=rule.id, roles=STATEMENT_ROLES, params={"period_unit": "day"})
    spec = render_enforce_spec(rule.enforce[0], rule, binding)
    assert spec["period_unit"] == "day"
    assert spec["sources"] == [{"table": "postings", "key": "account_id",
                                "time_column": "posted_at", "amount_column": "signed_amount",
                                "direction": "signed"}]
    default = render_enforce_spec(rule.enforce[0], rule, RuleBinding(rule=rule.id,
                                                                    roles=STATEMENT_ROLES))
    assert default["period_unit"] == "month"


def test_a_param_outside_its_choices_is_refused_in_enforce():
    rule = get_rule("accounting.statement_totals_match")
    binding = RuleBinding(rule=rule.id, roles=STATEMENT_ROLES, params={"period_unit": "week"})
    with pytest.raises(RuleError, match="period_unit"):
        render_enforce_spec(rule.enforce[0], rule, binding)


def test_a_list_param_stays_a_list():
    from misata.rules.model import EnforceEntry

    rule = get_rule("physical.running_draws_power")
    entry = EnforceEntry(kind="constraint", spec={
        "table": "{table}", "type": "when_then", "when_column": "{state}", "when_op": "in",
        "when_value": "{$running_values}", "then_column": "{current}", "then": "not_null"})
    binding = RuleBinding(rule=rule.id, roles=RUNNING["roles"],
                          params={"running_values": ["running", "busy"]})
    spec = render_enforce_spec(entry, rule, binding)
    assert spec["when_value"] == ["running", "busy"] and spec["when_column"] == "state"


def test_the_entity_key_comes_from_the_join():
    rule = get_rule("accounting.first_statement_opening")
    binding = RuleBinding(rule=rule.id, roles={
        **OPENING_ROLES, "account": JoinBinding(keys=[("account_id", "acct_id")])})
    spec = render_enforce_spec(rule.enforce[0], rule, binding)
    assert spec["entity"] == {"table": "accounts", "opening_column": "opening_balance",
                              "key": "acct_id"}


def test_a_composite_entity_join_is_refused():
    rule = get_rule("accounting.first_statement_opening")
    binding = RuleBinding(rule=rule.id, roles={**OPENING_ROLES, "account": JoinBinding(
        keys=[("account_id", "account_id"), ("period", "period")])})
    with pytest.raises(RuleError, match="one column"):
        render_enforce_spec(rule.enforce[0], rule, binding)


def test_an_entity_join_off_the_ledger_key_is_refused():
    rule = get_rule("accounting.first_statement_opening")
    binding = RuleBinding(rule=rule.id, roles={
        **OPENING_ROLES, "account": JoinBinding(keys=[("owner_id", "account_id")])})
    with pytest.raises(RuleError, match="sku"):
        render_enforce_spec(rule.enforce[0], rule, binding)


def test_a_stock_flow_field_the_engine_lacks_is_unenforceable():
    from misata.rules.enforce import _compile_stock_flow

    config = misata.compat.from_dict_schema(STOCK_SPEC)
    with pytest.raises(EnforcementConflict) as e:
        _compile_stock_flow(config, {"table": "inventory", "sku_column": "sku",
                                     "entity": {"table": "inventory", "key": "sku",
                                                "currency": "EUR"}})
    assert e.value.kind == "rule_unenforceable" and "currency" in e.value.arithmetic


def test_period_unit_on_a_simulated_ledger_is_unenforceable():
    from misata.rules.enforce import _compile_stock_flow

    config = misata.compat.from_dict_schema(STOCK_SPEC)
    with pytest.raises(EnforcementConflict) as e:
        _compile_stock_flow(config, {"table": "inventory", "sku_column": "sku",
                                     "period_unit": "month"})
    assert e.value.kind == "rule_unenforceable" and "period_unit" in e.value.arithmetic


STATEMENTS_SPEC = {
    "name": "statements", "seed": 9,
    "tables": {
        "accounts": {"rows": 25, "columns": {
            "account_id": {"type": "integer", "primary_key": True},
            "opening_balance": {"type": "float", "min": 0, "max": 900, "decimals": 2}}},
        "postings": {"rows": 600, "columns": {
            "posting_id": {"type": "integer", "primary_key": True},
            "account_id": {"type": "integer"},
            "posted_at": {"type": "datetime", "start": "2024-01-01", "end": "2024-06-30"},
            "signed_amount": {"type": "float", "min": -150, "max": 200, "decimals": 2}}},
        "statements": {"rows": 1, "columns": {
            "account_id": {"type": "integer"}, "period": {"type": "string"},
            "opening_balance": {"type": "float"}, "credits": {"type": "float"},
            "debits": {"type": "float"}, "closing_balance": {"type": "float"}}}},
    "relationships": [
        {"parent_table": "accounts", "child_table": "postings",
         "parent_key": "account_id", "child_key": "account_id"},
        {"parent_table": "accounts", "child_table": "statements",
         "parent_key": "account_id", "child_key": "account_id"}],
}
STATEMENT_LEDGER = {
    "table": "statements", "sku_column": "account_id", "period_column": "period",
    "open_column": "opening_balance", "received_column": "credits",
    "shipped_column": "debits", "close_column": "closing_balance",
    "period_unit": "month", "allow_negative": True,
    "sources": [{"table": "postings", "key": "account_id", "time_column": "posted_at",
                 "amount_column": "signed_amount", "direction": "signed"}],
    "entity": {"table": "accounts", "key": "account_id", "opening_column": "opening_balance"},
}
ACCOUNTING_BINDINGS = [
    {"rule": "accounting.statement_totals_match", "roles": STATEMENT_ROLES},
    {"rule": "accounting.opening_equals_prior_closing", "roles": {
        "ledger": "statements", "entity": "account_id", "period": "period",
        "opening": "opening_balance", "closing": "closing_balance"}},
    {"rule": "accounting.first_statement_opening", "roles": OPENING_ROLES},
]


def _rules_hold(config, tmp_path, allowed=()) -> dict:
    pytest.importorskip("duckdb")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(config)
    result = attest(_write(tables, tmp_path), config, write=False)
    rules = {r["rule"]: r for r in result.statement["predicate"]["rules"]}
    failed = [i["id"] for i in result.statement["predicate"]["invariants"]
              if not i["passed"] and i["id"] not in allowed]
    assert not failed and all(r["status"] == "passed" for r in rules.values()), failed
    return rules


def test_statement_totals_compile_into_a_posted_ledger_and_hold(tmp_path):
    spec = copy.deepcopy(STATEMENTS_SPEC)
    spec["tables"]["statements"]["columns"] = {
        name: {"type": "integer" if name == "account_id" else
               "string" if name == "period" else "float"}
        for name in ("account_id", "period", "opening_stock", "credits", "debits",
                     "closing_stock")}
    spec["rules"] = [{**ACCOUNTING_BINDINGS[0], "params": {"period_unit": "month"}}]
    config = misata.compat.from_dict_schema(spec)
    comp = compile_rules(config)
    assert comp.conflicts == () and len(comp.rules[0].added) == 1
    (flow,) = comp.schema.stock_flows
    assert flow.sourced and flow.period_unit == "month" and flow.sources[0].table == "postings"
    # The rule names no opening, so balances start at zero and the ledger it
    # adds, which does not allow negative levels, may dip below it.
    rules = _rules_hold(config, tmp_path, allowed={"statements.stock_flow.non_negative"})
    assert rules["accounting.statement_totals_match"]["status"] == "passed"


def test_the_accounting_stock_flow_rules_hold_on_a_declared_posted_ledger(tmp_path):
    spec = _with(STATEMENTS_SPEC, stock_flows=[STATEMENT_LEDGER], rules=ACCOUNTING_BINDINGS)
    config = misata.compat.from_dict_schema(spec)
    comp = compile_rules(config)
    assert comp.conflicts == ()
    assert [len(r.satisfied) for r in comp.rules] == [1, 1, 1]
    rules = _rules_hold(config, tmp_path)
    assert {rule: entry["status"] for rule, entry in rules.items()
            if rule.startswith("accounting.")} == {
        "accounting.statement_totals_match": "passed",
        "accounting.opening_equals_prior_closing": "passed",
        "accounting.first_statement_opening": "passed"}


def test_a_rule_naming_other_sources_conflicts_with_the_declared_ledger():
    extra = {"table": "postings", "key": "account_id", "time_column": "posted_at",
             "amount_column": "signed_amount", "direction": "signed",
             "where": {"account_id": 1}}
    ledger = {**STATEMENT_LEDGER, "sources": [extra]}
    spec = _with(STATEMENTS_SPEC, stock_flows=[ledger], rules=ACCOUNTING_BINDINGS[:1])
    conflicts = find_conflicts(misata.compat.from_dict_schema(spec))
    assert [c.kind for c in conflicts] == ["rule_enforcement_conflict"]
    assert "sources" in conflicts[0].arithmetic


def test_an_entity_entry_compares_only_the_fields_it_names():
    from misata.rules.enforce import _compile_stock_flow

    ledger = {**STATEMENT_LEDGER, "entity": {**STATEMENT_LEDGER["entity"],
                                             "balance_column": "opening_balance"}}
    config = misata.compat.from_dict_schema(_with(STATEMENTS_SPEC, stock_flows=[ledger]))
    assert _compile_stock_flow(config, {
        "table": "statements", "entity": {"table": "accounts", "key": "account_id",
                                          "opening_column": "opening_balance"}})[0] == "satisfied"
    with pytest.raises(EnforcementConflict):
        _compile_stock_flow(config, {"table": "statements", "entity": {
            "table": "accounts", "key": "account_id", "opening_column": "balance"}})


# --------------------------------------------------------------------------- #
# Implied rules
# --------------------------------------------------------------------------- #

def test_implied_rules_never_refuse():
    for periods in (PERIODS, ["b", "a", "c"]):
        spec = copy.deepcopy(STOCK_SPEC)
        spec["stock_flows"][0]["periods"] = periods
        config = misata.compat.from_dict_schema(spec)
        comp = compile_rules(config)
        assert comp.rules == () and comp.conflicts == ()
        assert find_conflicts(config) == []
        assert len(misata.generate_from_schema(config)["inventory"]) > 0


def test_a_lenient_coherence_check_sees_implied_rules_without_declarations(monkeypatch):
    import misata.rules.binding as binding_module

    calls = []
    original = binding_module.bound_rules

    def spy(schema, *, strict=True):
        calls.append(strict)
        return original(schema, strict=strict)

    monkeypatch.setattr(binding_module, "bound_rules", spy)
    assert _detect_domain_rule_violation({}, None) == [] and calls == []
    config = misata.compat.from_dict_schema(TELEMETRY)
    assert _detect_domain_rule_violation({}, config) == [] and calls == [False]


# --------------------------------------------------------------------------- #
# Explain, attestation and determinism
# --------------------------------------------------------------------------- #

def test_explain_lists_rules_and_their_declarations():
    plan = misata.explain(misata.compat.from_dict_schema(SPEC))
    entry = plan.to_dict()["rules"][0]
    assert entry == {"rule": "insurance.paid_le_claimed", "version": 1, "source": "declared",
                     "table": "claims",
                     "title": "A claim is never paid above the amount claimed",
                     "added": [CAP], "satisfied": []}
    summary = plan.summary()
    assert "Rules:" in summary and "inequality amount_paid <= amount_claimed" in summary
    assert ("  insurance.paid_le_claimed@1 [claims] (declared): added 1, already declared 0"
            in summary)
    assert any(i["id"] == "claims.amount_paid<=amount_claimed.inequality"
               for i in plan.invariants)


def test_explain_lists_implied_and_omitted_rules():
    plan = misata.explain(misata.compat.from_dict_schema(STOCK_SPEC))
    (entry,) = plan.to_dict()["rules"]
    assert (entry["rule"], entry["source"], entry["table"]) == (
        "accounting.opening_equals_prior_closing", "implied", "inventory")
    assert entry["added"] == [] and entry["satisfied"]

    spec = copy.deepcopy(STOCK_SPEC)
    spec["stock_flows"][0]["periods"] = ["b", "a", "c"]
    plan = misata.explain(misata.compat.from_dict_schema(spec))
    assert plan.to_dict()["rules"] == []
    (omitted,) = plan.to_dict()["omitted_rules"]
    assert omitted["rule"] == "accounting.opening_equals_prior_closing"
    assert omitted["reason"] == "period labels do not sort in declared order"
    assert "omitted: period labels do not sort in declared order" in plan.summary()


def test_explain_cli_carries_rules_and_exits_3_on_a_compile_conflict(tmp_path):
    from misata.cli import main

    good, bad = tmp_path / "good.json", tmp_path / "bad.json"
    good.write_text(json.dumps(SPEC))
    bad.write_text(json.dumps(_with(TELEMETRY, rules=[RUNNING])))
    runner = CliRunner()
    done = runner.invoke(main, ["explain", str(good), "--json"])
    assert done.exit_code == 0, done.output
    assert json.loads(done.stdout)["data"]["explanation"]["rules"][0]["added"] == [CAP]
    refused = runner.invoke(main, ["explain", str(bad), "--json"])
    assert refused.exit_code == 3
    envelope = json.loads(refused.stdout)
    assert envelope["conflicts"][0]["kind"] == "rule_unenforceable"


def test_attest_certifies_the_compiled_declarations(tmp_path):
    config = misata.compat.from_dict_schema(SPEC)
    tables = misata.generate_from_schema(config)
    result = attest(_write(tables, tmp_path), config, write=False)
    ids = [i["id"] for i in result.invariants]
    assert "claims.amount_paid<=amount_claimed.inequality" in ids
    assert result.passed
    assert "claims.amount_paid<=amount_claimed.inequality" not in [
        i.id for i in derive_invariants(config)]


def test_attest_certifies_an_implied_rule_once_when_also_passed(tmp_path):
    config = misata.compat.from_dict_schema(STOCK_SPEC)
    tables = misata.generate_from_schema(config)
    explicit = RuleBinding(rule="accounting.opening_equals_prior_closing", roles=STOCK_ROLES)
    result = attest(_write(tables, tmp_path), config, rules=[explicit], write=False)
    assert [(r["rule"], r["source"]) for r in result.rules] == [
        ("accounting.opening_equals_prior_closing", "declared")]


def test_same_seed_same_fingerprint_with_rules():
    a = misata.generate_from_schema(misata.compat.from_dict_schema(SPEC))
    b = misata.generate_from_schema(misata.compat.from_dict_schema(SPEC))
    assert misata.fingerprint(a)["__all__"] == misata.fingerprint(b)["__all__"]


def test_rules_hold_in_small_batches_and_stream_like_a_whole_run():
    import pandas as pd

    from misata.simulator import DataSimulator

    tight = misata.compat.from_dict_schema(_with_paid_range(SPEC, 0, 5000))
    whole = misata.generate_from_schema(tight)
    batches = [frame for name, frame in chunked(tight, 7).generate_all()
               if name == "claims"]
    small = pd.concat(batches, ignore_index=True)
    assert (small["amount_paid"] > small["amount_claimed"]).sum() == 0
    streamed: dict = {}
    for name, frame in misata.generate_stream(tight):
        streamed.setdefault(name, []).append(frame)
    streamed = {name: pd.concat(frames, ignore_index=True) for name, frames in streamed.items()}
    assert misata.fingerprint(streamed)["__all__"] == misata.fingerprint(whole)["__all__"]


def test_a_relationship_entry_field_outside_set_is_refused_not_dropped():
    from misata.rules.enforce import _compile_relationship

    config = misata.compat.from_dict_schema(POLICY_CLAIMS_SPEC)
    with pytest.raises(EnforcementConflict) as e:
        _compile_relationship(config, {"parent_table": "policies", "child_table": "claims",
                                       "min_children": 1})
    assert e.value.kind == "rule_unenforceable" and "min_children" in e.value.arithmetic
    assert config.relationships[0].min_children == 0


def test_explain_lists_an_implied_rule_once_when_it_is_also_declared():
    spec = _with(STOCK_SPEC, rules=[
        {"rule": "accounting.opening_equals_prior_closing", "roles": STOCK_ROLES}])
    rules = misata.explain(misata.compat.from_dict_schema(spec)).to_dict()["rules"]
    assert [(r["rule"], r["source"]) for r in rules] == [
        ("accounting.opening_equals_prior_closing", "declared")]


# --------------------------------------------------------------------------- #
# Ledgers located by what they post
# --------------------------------------------------------------------------- #

def _bank(*bindings: dict, **ledger_changes) -> dict:
    from test_sourced_stock_flow import BANK_MINI

    spec = copy.deepcopy(BANK_MINI)
    spec["stock_flows"][0].update(ledger_changes)
    spec["rules"] = list(bindings)
    return spec


BALANCE = {"rule": "banking.balance_equals_opening_plus_posted", "roles": {
    "accounts": "accounts", "account_key": "account_id", "balance": "balance",
    "opening": "opening_balance", "postings": "transactions", "posting_entity": "account_id",
    "posting_time": "transaction_date", "posting_amount": "signed_amount",
    "posting_status": "status", "fees": "fees", "fee_entity": "account_id",
    "fee_time": "fee_date", "fee_amount": "amount"}}
REG_E = {"rule": "banking.reg_e_overdraft_opt_in", "roles": {
    "fees": "fees", "fee_type": "fee_type", "transactions": "transactions",
    "channel": "channel", "recurring": "is_recurring", "eligible": "overdraft_eligible",
    "accounts": "accounts", "opted_in": "overdraft_opt_in"}}
ELIGIBLE = ("((channel != 'card') & (channel != 'atm')) | is_recurring "
            "| @accounts.overdraft_opt_in")


def test_an_entry_naming_no_ledger_is_held_by_the_one_posting_its_tables():
    comp = compile_rules(misata.compat.from_dict_schema(_bank(BALANCE)))
    assert comp.conflicts == ()
    (rule,) = comp.rules
    assert rule.added == () and len(rule.satisfied) == 1
    assert rule.satisfied[0].startswith("daily_balances: stock_flow ")


def test_a_single_where_value_is_the_same_condition_as_a_list_of_it():
    spec = _bank(BALANCE)
    spec["stock_flows"][0]["sources"][0]["where"] = {"status": ["completed"]}
    assert compile_rules(misata.compat.from_dict_schema(spec)).conflicts == ()


def test_a_ledger_posting_other_tables_conflicts():
    spec = _bank(BALANCE)
    spec["stock_flows"][0]["sources"][0]["where"] = {"status": ["completed", "pending"]}
    conflicts = find_conflicts(misata.compat.from_dict_schema(spec))
    assert [c.kind for c in conflicts] == ["rule_enforcement_conflict"]
    assert "sources" in conflicts[0].arithmetic


def test_an_entry_naming_no_ledger_is_refused_without_one():
    spec = _bank(BALANCE)
    spec.pop("stock_flows")
    conflicts = find_conflicts(misata.compat.from_dict_schema(spec))
    assert [c.kind for c in conflicts] == ["rule_unenforceable"]
    assert "no stock flow posts" in conflicts[0].arithmetic
    assert "declare a stock flow" in conflicts[0].remedy


def test_an_entry_naming_no_ledger_is_refused_when_two_post_its_tables():
    spec = _bank(BALANCE)
    second = copy.deepcopy(spec["stock_flows"][0])
    second.update(table="monthly", period_unit="month", fee=None)
    spec["tables"]["monthly"] = copy.deepcopy(spec["tables"]["daily_balances"])
    spec["stock_flows"].append(second)
    conflicts = [c for c in find_conflicts(misata.compat.from_dict_schema(spec))
                 if c.kind.startswith("rule_")]
    assert [c.kind for c in conflicts] == ["rule_unenforceable"]
    assert "daily_balances, monthly" in conflicts[0].arithmetic
    assert "entity.balance_column=balance" in conflicts[0].remedy
    assert "monthly has entity.table=accounts" in conflicts[0].remedy


def test_the_overdraft_opt_in_holds_on_a_fee_charged_only_on_eligible_debits():
    spec = _bank(REG_E)
    spec["tables"]["transactions"]["columns"].update({
        "is_recurring": {"type": "boolean"},
        "overdraft_eligible": {"type": "boolean", "formula": ELIGIBLE}})
    fee = spec["stock_flows"][0]["fee"]
    fee.pop("entity_where")
    fee["where"] = {"overdraft_eligible": True}
    assert compile_rules(misata.compat.from_dict_schema(spec)).conflicts == ()
    fee["where"] = {"channel": "card"}
    conflicts = find_conflicts(misata.compat.from_dict_schema(spec))
    assert [c.kind for c in conflicts] == ["rule_enforcement_conflict"]
    assert "overdraft_eligible" in conflicts[0].arithmetic


def test_the_overdraft_eligibility_must_be_a_formula():
    spec = _bank(REG_E)
    spec["tables"]["transactions"]["columns"].update({
        "is_recurring": {"type": "boolean"}, "overdraft_eligible": {"type": "boolean"}})
    conflicts = find_conflicts(misata.compat.from_dict_schema(spec))
    assert [c.kind for c in conflicts] == ["rule_role_unbound"]
    assert "transactions.overdraft_eligible" in conflicts[0].remedy


QUIET = {"transactions": "transactions", "time": "transaction_date", "accounts": "accounts",
         "closed_at": "closed_at"}


def _quiet_accounts(*transitions: tuple[str, str]) -> dict:
    return {
        "name": "quiet", "seed": 4,
        "tables": {
            "accounts": {"rows": 60, "columns": {
                "account_id": {"type": "int", "unique": True, "min": 1, "max": 60},
                "status": {"type": "categorical", "choices": ["active", "dormant", "closed"]},
                "opened_at": {"type": "date", "start": "2022-01-01", "end": "2023-06-30"},
                "inactive_since": {"type": "date"}, "closed_at": {"type": "date"}}},
            "transactions": {"rows": 900, "columns": {
                "transaction_id": {"type": "int", "unique": True, "min": 1, "max": 900},
                "account_id": {"type": "int"},
                "transaction_date": {"type": "date", "start": "2022-01-01",
                                     "end": "2024-12-31"}}}},
        "relationships": [{"parent_table": "accounts", "child_table": "transactions",
                           "parent_key": "account_id", "child_key": "account_id",
                           "parent_time": "opened_at", "parent_end": "inactive_since",
                           "child_time": "transaction_date"}],
        "lifecycles": [{"name": "account_status", "table": "accounts", "state_column": "status",
                        "start_column": "opened_at", "initial": "active",
                        "states": [{"name": "active"},
                                   {"name": "dormant", "timestamp": "inactive_since"},
                                   {"name": "closed", "timestamp": "closed_at",
                                    "terminal": True}],
                        "transitions": [list(t) for t in transitions],
                        "weights": {"active": 0.5, "dormant": 0.25, "closed": 0.25},
                        "max_days_per_step": 300}],
        "rules": [{"rule": "banking.no_activity_after_close", "roles": QUIET}],
    }


def test_an_end_reached_before_closing_on_every_route_holds_no_activity_after_close(tmp_path):
    config = misata.compat.from_dict_schema(_quiet_accounts(("active", "dormant"),
                                                     ("dormant", "closed")))
    comp = compile_rules(config)
    assert comp.conflicts == ()
    (satisfied,) = comp.rules[0].satisfied
    assert "parent_end=inactive_since" in satisfied and "account_status" in satisfied
    assert comp.schema.relationships[0].parent_end == "inactive_since"
    tables = misata.generate_from_schema(config)
    for name, frame in tables.items():
        frame.to_csv(tmp_path / f"{name}.csv", index=False)
    result = attest(tmp_path, config, write=False)
    assert result.passed, result.summary()
    assert result.rules[0]["status"] == "passed"


def test_an_end_some_route_to_closing_skips_is_still_a_conflict():
    config = misata.compat.from_dict_schema(_quiet_accounts(
        ("active", "dormant"), ("dormant", "closed"), ("active", "closed")))
    conflicts = compile_rules(config).conflicts
    assert [c.kind for c in conflicts] == ["rule_enforcement_conflict"]
    assert "parent_end='inactive_since'" in conflicts[0].arithmetic


def test_an_earlier_end_another_pass_rewrites_does_not_hold_the_rule():
    spec = _quiet_accounts(("active", "dormant"), ("dormant", "closed"))
    spec["missingness"] = [{"table": "accounts", "column": "inactive_since", "rate": 0.2}]
    conflicts = compile_rules(misata.compat.from_dict_schema(spec)).conflicts
    assert [c.kind for c in conflicts] == ["rule_enforcement_conflict"]
