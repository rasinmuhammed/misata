"""Every sentence template attests PASSED against its own schema.

A template is the fastest way into Misata, so a template whose rows break a
declaration its own certificate carries is a broken promise on first use.
Each of the sentences pinned by ``tools/snapshot_goldens.py`` is generated
at both recorded seeds, written to Parquet and attested.

The cascade checks pin what a ``propagate_to`` cascade certifies: the
children of every parent the condition selects carry the cascaded value, and
no other child does.
"""

from __future__ import annotations

import importlib.util
import warnings
from pathlib import Path

import pandas as pd
import pytest

import misata
from misata.attestation import attest
from misata.schema import Column, Relationship, ScenarioEvent, SchemaConfig, Table

ROOT = Path(__file__).resolve().parent.parent


def _snapshot():
    spec = importlib.util.spec_from_file_location("snapshot_goldens", ROOT / "tools" / "snapshot_goldens.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SNAPSHOT = _snapshot()

CASES = [pytest.param(sentence, seed, id=f"{domain}-seed{seed}")
         for domain, sentence in SNAPSHOT.SENTENCES.items() for seed in SNAPSHOT.SEEDS]


def _write(tables: dict[str, pd.DataFrame], folder: Path) -> Path:
    for name, df in tables.items():
        df.to_parquet(folder / f"{name}.parquet")
    return folder


def _failures(attestation) -> list[str]:
    return [f"{f['id']}: observed {f.get('observed')}" for f in attestation.failures]


@pytest.mark.parametrize("sentence, seed", CASES)
def test_template_attests(sentence: str, seed: int, tmp_path: Path):
    schema = misata.parse(sentence, rows=1_000)
    schema.seed = seed
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(schema)
    attestation = attest(_write(tables, tmp_path), schema, write=False)
    assert attestation.passed, _failures(attestation)


@pytest.mark.parametrize("sentence", ["A SaaS company with 1,000 customers",
                                      "A SaaS company with 5k users and 20% churn"])
def test_saas_sentences_attest(sentence: str, tmp_path: Path):
    schema = misata.parse(sentence)
    schema.seed = 42
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(schema)
    attestation = attest(_write(tables, tmp_path), schema, write=False)
    assert attestation.passed, _failures(attestation)


def _cascade_schema() -> SchemaConfig:
    return SchemaConfig(
        name="cascade",
        tables=[Table(name="users", row_count=200), Table(name="subscriptions", row_count=600)],
        columns={
            "users": [
                Column(name="user_id", type="int", unique=True,
                       distribution_params={"min": 1, "max": 200}),
                Column(name="churned", type="boolean", distribution_params={"probability": 0.3}),
            ],
            "subscriptions": [
                Column(name="subscription_id", type="int", unique=True,
                       distribution_params={"min": 1, "max": 600}),
                Column(name="user_id", type="foreign_key", distribution_params={}),
                Column(name="status", type="categorical",
                       distribution_params={"choices": ["active", "paused"]}),
            ],
        },
        relationships=[Relationship(parent_table="users", child_table="subscriptions",
                                    parent_key="user_id", child_key="user_id")],
        events=[ScenarioEvent(name="churn", table="users", column="churned",
                              condition="churned == True", modifier_type="set",
                              modifier_value=True,
                              propagate_to={"subscriptions": {"status": "cancelled"}})],
        seed=11,
    )


def _cascade_tables():
    schema = _cascade_schema()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(schema)
    return schema, tables


def test_cascade_is_certified(tmp_path: Path):
    schema, tables = _cascade_tables()
    attestation = attest(_write(tables, tmp_path), schema, write=False)
    assert attestation.passed, _failures(attestation)
    ids = {i["id"] for i in attestation.invariants}
    assert "subscriptions.status.cascade.churn" in ids
    assert "subscriptions.status.cascade_only.churn" in ids


def test_cascade_value_outside_flagged_parents_fails(tmp_path: Path):
    schema, tables = _cascade_tables()
    subs, users = tables["subscriptions"].copy(), tables["users"]
    kept = set(users.loc[~users["churned"].astype(bool), "user_id"])
    row = subs.index[subs["user_id"].isin(kept)][0]
    subs.loc[row, "status"] = "cancelled"
    tables["subscriptions"] = subs
    attestation = attest(_write(tables, tmp_path), schema, write=False)
    assert {f["id"] for f in attestation.failures} == {"subscriptions.status.cascade_only.churn"}


def test_flagged_parent_child_without_value_fails(tmp_path: Path):
    schema, tables = _cascade_tables()
    subs, users = tables["subscriptions"].copy(), tables["users"]
    churned = set(users.loc[users["churned"].astype(bool), "user_id"])
    row = subs.index[subs["user_id"].isin(churned)][0]
    subs.loc[row, "status"] = "active"
    tables["subscriptions"] = subs
    attestation = attest(_write(tables, tmp_path), schema, write=False)
    assert {f["id"] for f in attestation.failures} == {"subscriptions.status.cascade.churn"}


def test_value_outside_choices_and_cascade_still_fails_domain(tmp_path: Path):
    schema, tables = _cascade_tables()
    subs = tables["subscriptions"].copy()
    subs.loc[subs.index[0], "status"] = "refunded"
    tables["subscriptions"] = subs
    attestation = attest(_write(tables, tmp_path), schema, write=False)
    assert "subscriptions.status.domain" in {f["id"] for f in attestation.failures}


def _seats_schema(value: int) -> SchemaConfig:
    schema = _cascade_schema()
    schema.columns["subscriptions"][-1] = Column(name="seats", type="int",
                                                 distribution_params={"min": 0, "max": 3})
    schema.events[0].propagate_to = {"subscriptions": {"seats": value}}
    return schema


def test_a_cascade_value_inside_the_columns_range_is_not_exclusive(tmp_path: Path):
    schema = _seats_schema(0)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(schema)
    attestation = attest(_write(tables, tmp_path), schema, write=False)
    assert attestation.passed, _failures(attestation)
    ids = {i["id"] for i in attestation.invariants}
    assert "subscriptions.seats.cascade.churn" in ids
    assert "subscriptions.seats.cascade_only.churn" not in ids


def test_a_cascade_value_outside_the_columns_range_is_exclusive(tmp_path: Path):
    schema = _seats_schema(-1)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(schema)
    attestation = attest(_write(tables, tmp_path), schema, write=False)
    ids = {i["id"] for i in attestation.invariants}
    assert "subscriptions.seats.cascade_only.churn" in ids
    assert "subscriptions.seats.cascade_only.churn" not in {f["id"] for f in attestation.failures}


def test_an_event_reading_a_roll_up_is_refused():
    from misata.errors import InfeasibleSchema
    from misata.feasibility import find_conflicts

    schema = _cascade_schema()
    schema.columns["users"].append(Column(name="spend", type="float", distribution_params={
        "rollup": {"from_table": "subscriptions", "fk": "user_id", "agg": "sum",
                   "column": "price"}}))
    schema.columns["subscriptions"].append(Column(name="price", type="float",
                                                  distribution_params={"min": 1, "max": 50}))
    schema.events[0].condition = "spend > 100"
    conflicts = [c for c in find_conflicts(schema) if c.kind == "event_reads_rollup"]
    assert [c.where for c in conflicts] == ["users.spend"]
    assert "churn" in conflicts[0].declarations[0]
    with pytest.raises(InfeasibleSchema):
        misata.generate_from_schema(schema)
