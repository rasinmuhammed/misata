"""A ``when_then`` may not set, null or fill a column a formula computes.

Formulas run again after constraints so a derived column follows the
constrained inputs; a ``when_then`` written onto the derived column itself
would be overwritten by that run. The pair is refused before any row
exists, naming both declarations and pointing at ``where(...)`` inside the
formula. An inequality on a formula column is a check on the formula's
values: it holds when the formula satisfies it, and generation is refused
when the formula breaks it, rather than one overwriting the other.
"""

from __future__ import annotations

import warnings

import pytest

import misata
from misata.errors import InfeasibleSchema, SchemaValidationError
from misata.feasibility import find_conflicts

FORMULA = "round(amount_billed * ratio, 2)"


def _schema(constraint: dict, formula: str = FORMULA) -> dict:
    return {"__seed__": 42, "tables": {"claims": {"rows": 300, "columns": {
        "claim_id": {"type": "int", "unique": True},
        "outcome": {"type": "categorical", "choices": ["paid", "denied"],
                    "probabilities": [0.7, 0.3]},
        "amount_billed": {"type": "float", "min": 100, "max": 1000, "decimals": 2},
        "ratio": {"type": "float", "min": 0.5, "max": 0.9},
        "amount_allowed": {"type": "float", "formula": formula},
    }, "constraints": [constraint]}}}


def _when_then(then: str, column: str = "amount_allowed", **extra) -> dict:
    return {"name": "denied_rule", "type": "when_then", "when_column": "outcome",
            "when_value": "denied", "then_column": column, "then": then, **extra}


def _config(schema: dict):
    from misata.compat import from_dict_schema

    return from_dict_schema(schema)


@pytest.mark.parametrize("then, extra", [("set", {"then_value": 0}), ("null", {}),
                                         ("not_null", {})])
def test_when_then_on_formula_column_is_a_conflict(then: str, extra: dict):
    conflicts = [c for c in find_conflicts(_config(_schema(_when_then(then, **extra))))
                 if c.kind == "when_then_on_formula"]
    assert len(conflicts) == 1
    conflict = conflicts[0]
    assert conflict.where == "claims.amount_allowed"
    assert any("denied_rule" in d for d in conflict.declarations)
    assert any("formula" in d for d in conflict.declarations)
    assert ("null_if" if then == "null" else "where(") in conflict.remedy


def test_generation_refuses_when_then_on_formula_column():
    with pytest.raises(InfeasibleSchema) as raised:
        misata.generate_from_schema(_schema(_when_then("set", then_value=0)))
    assert isinstance(raised.value, SchemaValidationError)
    assert "when_then_on_formula" in {c.kind for c in raised.value.conflicts}


def test_explain_lists_the_conflict():
    explanation = misata.explain(_schema(_when_then("null")))
    assert "when_then_on_formula" in {c.kind for c in explanation.conflicts}


def test_when_then_on_formula_input_is_allowed():
    schema = _schema(_when_then("set", column="ratio", then_value=0.0))
    assert not [c for c in find_conflicts(_config(schema)) if c.kind == "when_then_on_formula"]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        claims = misata.generate_from_schema(schema)["claims"]
    denied = claims[claims["outcome"] == "denied"]
    assert (denied["amount_allowed"] == 0).all()


def test_inequality_on_formula_column_is_allowed():
    schema = _schema({"name": "allowed_le_billed", "type": "inequality",
                      "column_a": "amount_allowed", "operator": "<=",
                      "column_b": "amount_billed"})
    assert not [c for c in find_conflicts(_config(schema)) if c.kind == "when_then_on_formula"]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        claims = misata.generate_from_schema(schema)["claims"]
    assert (claims["amount_allowed"] <= claims["amount_billed"]).all()
    expected = (claims["amount_billed"] * claims["ratio"]).round(2)
    assert (claims["amount_allowed"] - expected).abs().max() < 1e-9


@pytest.mark.parametrize("rows", [300, 25_000])
def test_an_inequality_the_formula_breaks_is_refused(rows: int):
    schema = _schema({"name": "allowed_le_billed", "type": "inequality",
                      "column_a": "amount_allowed", "operator": "<=",
                      "column_b": "amount_billed"}, formula="amount_billed * 1.2")
    schema["tables"]["claims"]["rows"] = rows
    with pytest.raises(InfeasibleSchema) as raised:
        misata.generate_from_schema(schema)
    conflicts = [c for c in raised.value.conflicts if c.kind == "inequality_on_formula"]
    assert [c.where for c in conflicts] == ["claims.amount_allowed"]
    assert "allowed_le_billed" in conflicts[0].declarations[0]
    assert "amount_billed * 1.2" in conflicts[0].declarations[1]


def test_the_remedy_holds():
    schema = _schema({"name": "allowed_le_billed", "type": "inequality",
                      "column_a": "amount_allowed", "operator": "<=",
                      "column_b": "amount_billed"},
                     formula="where(outcome == 'denied', 0, round(amount_billed * ratio, 2))")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        claims = misata.generate_from_schema(schema)["claims"]
    denied = claims[claims["outcome"] == "denied"]
    assert len(denied) and (denied["amount_allowed"] == 0).all()


def test_the_null_remedy_holds():
    schema = _schema({"name": "allowed_le_billed", "type": "inequality",
                      "column_a": "amount_allowed", "operator": "<=",
                      "column_b": "amount_billed"})
    schema["tables"]["claims"]["columns"]["amount_allowed"]["null_if"] = {
        "column": "outcome", "values": ["denied"]}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        claims = misata.generate_from_schema(schema)["claims"]
    assert claims.loc[claims["outcome"] == "denied", "amount_allowed"].isna().all()
    assert claims.loc[claims["outcome"] == "paid", "amount_allowed"].notna().all()


def test_composition_ranks_the_formula_after_constraints():
    from misata.composition import find_overlaps

    schema = _schema({"name": "allowed_le_billed", "type": "inequality",
                      "column_a": "amount_allowed", "operator": "<=",
                      "column_b": "amount_billed"})
    overlaps = [o for o in find_overlaps(_config(schema)) if o.column == "amount_allowed"]
    assert len(overlaps) == 1
    assert overlaps[0].earlier == "constraint 'allowed_le_billed'"
    assert overlaps[0].later == "formula"
