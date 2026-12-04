"""Every table is yielded after every table it references.

A database with foreign keys on accepts rows only in that order, so the
property must hold whichever tables a post-generation pass holds back: a held
parent holds back its descendants.
"""

from __future__ import annotations

import warnings
from typing import Dict, List

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import misata
from misata.schema import (
    Column, Constraint, Lifecycle, LifecycleState, Missingness, Relationship, SchemaConfig, Table,
)
from misata.simulator import DataSimulator

warnings.filterwarnings("ignore")


def _yield_positions(config: SchemaConfig, **kwargs) -> Dict[str, List[int]]:
    positions: Dict[str, List[int]] = {}
    for i, (table, _batch) in enumerate(DataSimulator(config, batch_size=40).generate_all(**kwargs)):
        positions.setdefault(table, []).append(i)
    return positions


def _assert_parents_first(config: SchemaConfig, positions: Dict[str, List[int]]) -> None:
    for rel in config.relationships:
        if rel.parent_table == rel.child_table:
            continue
        if rel.parent_table not in positions or rel.child_table not in positions:
            continue
        assert max(positions[rel.parent_table]) < min(positions[rel.child_table]), (
            f"{rel.child_table} was yielded before its parent {rel.parent_table} finished")


def _chain(constraints=None, **declarations) -> SchemaConfig:
    """customers -> orders -> items, with ``constraints`` on customers."""
    return SchemaConfig(
        name="chain", seed=7,
        tables=[Table(name="customers", row_count=60, constraints=constraints or []),
                Table(name="orders", row_count=150),
                Table(name="items", row_count=300)],
        columns={
            "customers": [
                Column(name="customer_id", type="int", unique=True,
                       distribution_params={"distribution": "uniform", "min": 1, "max": 60}),
                Column(name="status", type="categorical",
                       distribution_params={"choices": ["open", "closed"]}),
                Column(name="created_at", type="datetime",
                       distribution_params={"start": "2024-01-01", "end": "2024-06-30"}),
                Column(name="closed_at", type="datetime", nullable=True,
                       distribution_params={"start": "2024-01-01", "end": "2024-12-31"}),
                Column(name="spend", type="float",
                       distribution_params={"distribution": "uniform", "min": 0, "max": 10}),
            ],
            "orders": [
                Column(name="order_id", type="int", unique=True,
                       distribution_params={"distribution": "uniform", "min": 1, "max": 150}),
                Column(name="customer_id", type="foreign_key"),
                Column(name="amount", type="float",
                       distribution_params={"distribution": "uniform", "min": 1, "max": 100}),
            ],
            "items": [
                Column(name="item_id", type="int", unique=True,
                       distribution_params={"distribution": "uniform", "min": 1, "max": 300}),
                Column(name="order_id", type="foreign_key"),
            ],
        },
        relationships=[
            Relationship(parent_table="customers", child_table="orders",
                         parent_key="customer_id", child_key="customer_id"),
            Relationship(parent_table="orders", child_table="items",
                         parent_key="order_id", child_key="order_id"),
        ],
        **declarations,
    )


def _with_rollup() -> SchemaConfig:
    config = _chain()
    spend = next(c for c in config.columns["customers"] if c.name == "spend")
    spend.distribution_params["rollup"] = {
        "from_table": "orders", "fk": "customer_id", "agg": "sum", "column": "amount"}
    return config


BUFFER_KINDS = {
    "inequality": lambda: _chain([Constraint(
        name="closed_after_created", type="inequality", column_a="closed_at",
        operator=">=", column_b="created_at", action="cap")]),
    "unique_combination": lambda: _chain([Constraint(
        name="one_status_per_day", type="unique_combination",
        group_by=["customer_id", "status"], action="drop")]),
    "rollup": _with_rollup,
    "lifecycle": lambda: _chain(lifecycles=[Lifecycle(
        name="account", table="customers", state_column="status", initial="open",
        states=[LifecycleState(name="open"),
                LifecycleState(name="closed", timestamp="closed_at", terminal=True)],
        transitions=[("open", "closed")])]),
    "missingness": lambda: _chain(missingness=[Missingness(
        table="customers", column="closed_at", rate=0.5)]),
}


@pytest.mark.parametrize("kind", sorted(BUFFER_KINDS))
def test_a_held_parent_holds_back_its_descendants(kind):
    config = BUFFER_KINDS[kind]()
    positions = _yield_positions(config)
    assert set(positions) == {"customers", "orders", "items"}
    _assert_parents_first(config, positions)


@pytest.mark.parametrize("kind", sorted(BUFFER_KINDS))
def test_holding_back_changes_the_order_and_never_the_rows(kind):
    config = BUFFER_KINDS[kind]()
    held = misata.fingerprint(misata.generate_from_schema(config))
    streamed: Dict[str, list] = {}
    for table, batch in DataSimulator(BUFFER_KINDS[kind](), batch_size=40).generate_all(
            bounded_memory=True):
        streamed.setdefault(table, []).append(batch)
    import pandas as pd
    tables = {t: pd.concat(b, ignore_index=True) for t, b in streamed.items()}
    if kind != "rollup":   # bounded memory computes a streamed roll-up from partials
        assert misata.fingerprint(tables) == held


def test_the_seeding_repro_inserts_with_foreign_keys_on(tmp_path):
    from misata.db import seed_database

    config = misata.from_ddl(
        "CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, created_at TIMESTAMP NOT NULL,"
        " closed_at TIMESTAMP, CHECK (closed_at IS NULL OR closed_at >= created_at));"
        "CREATE TABLE orders (order_id INTEGER PRIMARY KEY,"
        " customer_id INTEGER NOT NULL REFERENCES customers(customer_id));",
        default_rows=40)
    config.seed = 3
    report = seed_database(config, f"sqlite:///{tmp_path / 'x.db'}", create=True, use_llm=False)
    assert report.table_rows == {"customers": 40, "orders": 40}


@st.composite
def _dag(draw):
    """A random table DAG and a random set of tables a pass holds whole."""
    n = draw(st.integers(min_value=2, max_value=6))
    edges = sorted({(p, c) for c in range(1, n)
                    for p in draw(st.sets(st.integers(0, c - 1), max_size=2))})
    held = draw(st.sets(st.integers(0, n - 1), max_size=n))
    return n, edges, held


@settings(max_examples=40, deadline=None)
@given(_dag())
def test_any_held_set_keeps_every_parent_ahead_of_its_children(dag):
    n, edges, held = dag
    names = [f"t{i}" for i in range(n)]
    columns = {name: [Column(name="id", type="int", unique=True,
                             distribution_params={"distribution": "uniform", "min": 1, "max": 30})]
               for name in names}
    relationships = []
    for p, c in edges:
        columns[names[c]].append(Column(name=f"t{p}_id", type="foreign_key"))
        relationships.append(Relationship(parent_table=names[p], child_table=names[c],
                                          parent_key="id", child_key=f"t{p}_id"))
    config = SchemaConfig(name="dag", seed=1, columns=columns, relationships=relationships,
                          tables=[Table(name=name, row_count=30) for name in names])
    sim = DataSimulator(config, batch_size=10)
    plan_buffers = sim._plan_buffers

    def plan_with_held(*args, **kwargs):
        plan = plan_buffers(*args, **kwargs)
        plan.tables |= {names[i] for i in held}
        return plan

    sim._plan_buffers = plan_with_held  # type: ignore[method-assign]
    positions: Dict[str, List[int]] = {}
    for i, (table, _batch) in enumerate(sim.generate_all()):
        positions.setdefault(table, []).append(i)
    assert set(positions) == set(names)
    _assert_parents_first(config, positions)
