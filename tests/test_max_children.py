"""``max_children``: no parent holds more child rows than declared.

With ``min_children`` it bounds every parent's children to a range. The
bound holds on every batch of a streamed child table, is refused before
generation when the child table cannot fit under it or when the
relationship's other declarations put it out of reach, and is certified by
an invariant that recounts the children on the written files.
"""

from __future__ import annotations

import json
import warnings
from pathlib import Path

import pandas as pd
import pytest
from pydantic import ValidationError

import misata
from misata.attestation import attest
from misata.schema import Relationship, SchemaConfig
from misata.simulator import DataSimulator

INVARIANT = "customers.customer_id->orders.customer_id.max_children"


def _spec(max_children: int | None, children: int = 400, **relationship) -> dict:
    rel = {"parent_table": "customers", "parent_key": "customer_id",
           "child_table": "orders", "child_key": "customer_id", "min_children": 3,
           **({} if max_children is None else {"max_children": max_children}), **relationship}
    return {
        "__seed__": 7,
        "customers": {"__rows__": 100,
                      "customer_id": {"type": "integer", "unique": True, "min": 1, "max": 100},
                      "segment": {"type": "categorical", "choices": ["retail", "business"]}},
        "orders": {"__rows__": children,
                   "order_id": {"type": "integer", "unique": True, "min": 1, "max": children},
                   "customer_id": {"type": "foreign_key", "references": "customers.customer_id"},
                   "amount": {"type": "float", "min": 5, "max": 500}},
        "__relationships__": [rel],
    }


def _schema(max_children: int | None, children: int = 400, **relationship) -> SchemaConfig:
    return misata.compat.from_dict_schema(_spec(max_children, children, **relationship))


def _generate(schema: SchemaConfig) -> dict[str, pd.DataFrame]:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return misata.generate_from_schema(schema)


def _per_parent(tables: dict[str, pd.DataFrame]) -> pd.Series:
    return (tables["orders"]["customer_id"].value_counts()
            .reindex(tables["customers"]["customer_id"], fill_value=0))


def test_every_parent_stays_within_bounds():
    tables = _generate(_schema(5))
    counts = _per_parent(tables)
    assert counts.between(3, 5).all()
    assert len(tables["orders"]) == 400


def test_an_exact_figure_gives_every_parent_the_same_count():
    tables = _generate(_schema(4, children=400, min_children=4))
    assert set(_per_parent(tables)) == {4}


def test_bound_without_a_minimum_caps_popular_parents():
    tables = _generate(_schema(6, children=300, min_children=0))
    counts = _per_parent(tables)
    assert counts.max() <= 6 and len(tables["orders"]) == 300


def test_undeclared_bound_leaves_keys_unchanged():
    assert _schema(None).relationships[0].max_children is None
    first = _generate(_schema(None))["orders"]["customer_id"]
    assert _per_parent({"orders": first.to_frame(), "customers": pd.DataFrame(
        {"customer_id": range(1, 101)})}).max() > 5


def test_undeclared_bound_leaves_the_spec_digest_unchanged():
    assert "max_children" not in _schema(None).spec_json()
    assert '"max_children":5' in _schema(5).spec_json().replace(" ", "")


def test_streaming_respects_max_children():
    seen: list[pd.DataFrame] = []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for name, batch in DataSimulator(_schema(5), batch_size=50).generate_all():
            if name == "orders":
                seen.append(batch)
    orders = pd.concat(seen)
    counts = orders["customer_id"].value_counts().reindex(range(1, 101), fill_value=0)
    assert len(seen) == 8 and len(orders) == 400
    assert counts.between(3, 5).all()


def test_temporal_eligibility_composes_with_the_bound():
    spec = _spec(5)
    spec["customers"]["signed_up_at"] = {"type": "date", "start": "2024-01-01",
                                         "end": "2024-03-31"}
    spec["orders"]["ordered_at"] = {"type": "date", "start": "2024-04-01", "end": "2024-12-31"}
    spec["__relationships__"][0].update(parent_time="signed_up_at", child_time="ordered_at")
    tables = _generate(misata.compat.from_dict_schema(spec))
    assert _per_parent(tables).between(3, 5).all()


def test_capacity_conflict():
    conflicts = misata.explain(_schema(5, children=600)).conflicts
    assert "max_children_exceeds_capacity" in [c.kind for c in conflicts]


def test_capacity_conflict_refuses_generation():
    from misata.feasibility import InfeasibleSchema

    with pytest.raises(InfeasibleSchema) as refused:
        _generate(_schema(5, children=600))
    assert [c.kind for c in refused.value.conflicts] == ["max_children_exceeds_capacity"]


@pytest.mark.parametrize("extra", [
    {"filters": {"segment": "retail"}},
    {"min_children_when": {"segment": "retail"}},
    {"partition_by": ["segment"]},
])
def test_scope_conflict(extra):
    conflicts = misata.explain(_schema(5, **extra)).conflicts
    assert "max_children_scope" in [c.kind for c in conflicts]


def test_scope_conflict_for_a_self_reference():
    schema = misata.compat.from_dict_schema({
        "employees": {"__rows__": 50,
                      "employee_id": {"type": "integer", "unique": True, "min": 1, "max": 50},
                      "manager_id": {"type": "foreign_key", "references": "employees.employee_id"}},
        "__relationships__": [{"parent_table": "employees", "parent_key": "employee_id",
                               "child_table": "employees", "child_key": "manager_id",
                               "max_children": 8}],
    })
    assert "max_children_scope" in [c.kind for c in misata.explain(schema).conflicts]


def test_validator_rejects_max_below_min():
    with pytest.raises(ValidationError):
        Relationship(parent_table="customers", child_table="orders", parent_key="customer_id",
                     child_key="customer_id", min_children=4, max_children=3)


def test_validator_rejects_zero():
    with pytest.raises(ValidationError):
        Relationship(parent_table="customers", child_table="orders", parent_key="customer_id",
                     child_key="customer_id", max_children=0)


def test_attest_rechecks_max_children(tmp_path):
    schema = _schema(5)
    tables = _generate(schema)
    for name, df in tables.items():
        df.to_csv(tmp_path / f"{name}.csv", index=False)
    result = attest(tmp_path, schema, write=False)
    assert result.passed, result.summary()
    assert INVARIANT in {i["id"] for i in result.invariants}

    orders = pd.read_csv(tmp_path / "orders.csv")
    crowded = orders["customer_id"].value_counts().index[0]
    donors = orders.index[orders["customer_id"] != crowded][:6]
    orders.loc[donors, "customer_id"] = crowded
    orders.to_csv(tmp_path / "orders.csv", index=False)
    failures = {f["id"] for f in attest(tmp_path, schema, write=False).failures}
    assert INVARIANT in failures


def test_explain_reports_the_bound():
    plan = misata.explain(_schema(5)).to_dict()
    rel = next(r for r in plan["relationships"] if r["child"] == "orders")
    assert (rel["min_children"], rel["max_children"]) == (3, 5)


def test_yaml_inline_foreign_key_carries_the_bound():
    schema = misata.compat.from_dict_schema({
        "customers": {"__rows__": 10,
                      "customer_id": {"type": "integer", "unique": True, "min": 1, "max": 10}},
        "orders": {"__rows__": 20,
                   "customer_id": {"type": "foreign_key",
                                   "foreign_key": {"table": "customers", "column": "customer_id",
                                                   "max_children": 3}}},
    })
    assert schema.relationships[0].max_children == 3


def test_the_published_json_schema_accepts_the_bound():
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((Path(misata.__file__).parent / "_schemas" /
                         "misata.schema.json").read_text())
    document = {"name": "shop", "tables": {
        "customers": {"rows": 10, "columns": {"customer_id": {"type": "integer"}}},
        "orders": {"rows": 30, "columns": {"customer_id": {"type": "foreign_key"}}}},
        "relationships": [{"parent": "customers.customer_id", "child": "orders.customer_id",
                           "min_children": 1, "max_children": 5}]}
    assert list(jsonschema.Draft202012Validator(schema).iter_errors(document)) == []


def _dated_spec(seed: int, *, cap: int, low: int, parents: int = 100,
                children: int = 200) -> dict:
    """Customers and orders over the same year, orders placed only after signup."""
    return {
        "__seed__": seed,
        "customers": {"__rows__": parents,
                      "customer_id": {"type": "integer", "unique": True, "min": 1,
                                      "max": parents},
                      "signed_up_at": {"type": "date", "start": "2023-01-01",
                                       "end": "2023-12-31"}},
        "orders": {"__rows__": children,
                   "order_id": {"type": "integer", "unique": True, "min": 1, "max": children},
                   "customer_id": {"type": "foreign_key",
                                   "references": "customers.customer_id"},
                   "placed_at": {"type": "date", "start": "2023-01-01", "end": "2023-12-31"}},
        "__relationships__": [{"parent_table": "customers", "parent_key": "customer_id",
                               "child_table": "orders", "child_key": "customer_id",
                               "parent_time": "signed_up_at", "child_time": "placed_at",
                               "min_children": low, "max_children": cap}],
    }


def _attested(tmp_path: Path, schema: SchemaConfig, tables: dict[str, pd.DataFrame]) -> None:
    for name, df in tables.items():
        df.to_csv(tmp_path / f"{name}.csv", index=False)
    result = attest(tmp_path, schema, write=False)
    assert result.passed, result.summary()


def _placed_after_signup(tables: dict[str, pd.DataFrame], parent_time: str,
                         child_time: str, child: str = "orders") -> bool:
    born = tables["customers"].set_index("customer_id")[parent_time]
    at = pd.to_datetime(tables[child][child_time])
    return bool((at >= pd.to_datetime(tables[child]["customer_id"].map(born))).all())


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 42])
def test_eligibility_holds_a_bound_that_leaves_no_room(seed, tmp_path):
    schema = misata.compat.from_dict_schema(_dated_spec(seed, cap=2, low=0))
    tables = _generate(schema)
    assert _per_parent(tables).max() <= 2 and len(tables["orders"]) == 200
    assert _placed_after_signup(tables, "signed_up_at", "placed_at")
    _attested(tmp_path, schema, tables)


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 42])
def test_eligibility_holds_an_exact_figure(seed):
    tables = _generate(misata.compat.from_dict_schema(_dated_spec(seed, cap=2, low=2)))
    assert set(_per_parent(tables)) == {2}
    assert _placed_after_signup(tables, "signed_up_at", "placed_at")


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 42])
def test_eligibility_keeps_the_drawn_parent_when_the_bound_allows(seed):
    """With room to spare the bound changes no key the eligible draw chose."""
    spec = _dated_spec(seed, cap=50, low=0)
    bounded = _generate(misata.compat.from_dict_schema(spec))
    spec["__relationships__"][0].pop("max_children")
    free = _generate(misata.compat.from_dict_schema(spec))
    assert bounded["orders"]["customer_id"].equals(free["orders"]["customer_id"])


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 42])
@pytest.mark.parametrize("sentence, child, parent_time, child_time", [
    ("A fintech with 1500 customers, each with 1 to 3 accounts", "accounts",
     "created_at", "opened_at"),
    ("An insurance company with 1200 customers, each with 1 to 3 policies", "policies",
     "customer_since", "start_date"),
])
def test_a_sentence_range_holds_under_eligibility(sentence, child, parent_time, child_time,
                                                  seed, tmp_path):
    from misata.story_parser import StoryParser

    schema = StoryParser().parse(sentence)
    schema.seed = seed
    tables = _generate(schema)
    counts = (tables[child]["customer_id"].value_counts()
              .reindex(tables["customers"]["customer_id"], fill_value=0))
    assert counts.between(1, 3).all(), counts.describe()
    assert _placed_after_signup(tables, parent_time, child_time, child)
    _attested(tmp_path, schema, tables)


def test_batches_hold_the_bound_under_eligibility():
    """Rows settled 60 at a time still cover and bound every parent."""
    schema = misata.compat.from_dict_schema(_dated_spec(5, cap=3, low=1, children=250))
    seen: dict[str, list[pd.DataFrame]] = {"customers": [], "orders": []}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for name, batch in DataSimulator(schema, batch_size=60).generate_all():
            seen[name].append(batch)
    tables = {name: pd.concat(batches) for name, batches in seen.items()}
    counts = tables["orders"]["customer_id"].value_counts().reindex(range(1, 101), fill_value=0)
    assert counts.between(1, 3).all()
    assert _placed_after_signup(tables, "signed_up_at", "placed_at")


def test_rows_before_the_first_parent_are_moved_rather_than_left_in_breach():
    from misata.exceptions import ConformanceWarning

    for seed in range(1, 9):
        schema = misata.compat.from_dict_schema(_dated_spec(seed, cap=2, low=0))
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            tables = misata.generate_from_schema(schema)
        assert _placed_after_signup(tables, "signed_up_at", "placed_at")
        assert not [w for w in caught if issubclass(w.category, ConformanceWarning)]


def test_parents_starting_after_every_row_are_refused_under_a_bound():
    from misata.feasibility import InfeasibleSchema

    spec = _dated_spec(3, cap=3, low=1)
    spec["orders"]["placed_at"]["end"] = "2023-09-30"
    schema = misata.compat.from_dict_schema(spec)
    conflicts = misata.explain(schema).conflicts
    refused = [c for c in conflicts if c.kind == "max_children_out_of_reach"]
    assert refused and refused[0].where == "orders.customer_id"
    assert "2023-12-31" in refused[0].arithmetic and "2023-09-30" in refused[0].arithmetic
    with pytest.raises(InfeasibleSchema):
        _generate(schema)


def test_a_bound_read_through_another_tables_moment_is_refused():
    spec = _dated_spec(3, cap=3, low=1)
    spec["order_lines"] = {
        "__rows__": 300,
        "line_id": {"type": "integer", "unique": True, "min": 1, "max": 300},
        "order_id": {"type": "foreign_key", "references": "orders.order_id"},
        "customer_id": {"type": "foreign_key", "references": "customers.customer_id"}}
    spec["__relationships__"] = [
        {"parent_table": "orders", "parent_key": "order_id",
         "child_table": "order_lines", "child_key": "order_id"},
        {"parent_table": "customers", "parent_key": "customer_id",
         "child_table": "order_lines", "child_key": "customer_id",
         "parent_time": "signed_up_at", "child_time": "placed_at",
         "child_time_table": "orders", "max_children": 5}]
    conflicts = misata.explain(misata.compat.from_dict_schema(spec)).conflicts
    scope = [c for c in conflicts if c.kind == "max_children_scope"]
    assert scope and "orders.placed_at" in " ".join(scope[0].declarations)
