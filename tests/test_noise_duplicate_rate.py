"""``noise_config.duplicate_rate`` makes near-duplicate rows under fresh keys.

A duplicate record is the same entity entered twice under two surrogate
keys. The rate overwrites rows with copies of other rows, as the
``duplicates`` declaration does: the declared row count holds, primary
keys, unique columns and the keys children reference stay as generated,
and the data still attests PASSED.
"""

from __future__ import annotations

import warnings
from pathlib import Path

import pytest

import misata
from misata.attestation import attest


def _schema(rate: float = 0.05, *, exact: bool = True) -> dict:
    return {"seed": 42, "noise": {"duplicate_rate": rate, "exact_duplicates": exact},
            "tables": {
                "customers": {"rows": 1000, "columns": {
                    "customer_id": {"type": "int", "unique": True},
                    "email": {"type": "string", "text_type": "email", "unique": True},
                    "name": {"type": "string", "text_type": "name"},
                    "segment": {"type": "categorical", "choices": ["smb", "mid", "ent"]},
                    "credit": {"type": "float", "min": 100, "max": 5000, "decimals": 2}}},
                "orders": {"rows": 3000, "columns": {
                    "order_id": {"type": "int", "unique": True},
                    "customer_id": {"type": "foreign_key"},
                    "amount": {"type": "float", "min": 5, "max": 500, "decimals": 2}}}},
            "relationships": [{"parent_table": "customers", "child_table": "orders",
                               "parent_key": "customer_id", "child_key": "customer_id"}]}


def _generate(schema: dict):
    config = misata.load_schema(schema)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return config, misata.generate_from_schema(config)


def test_row_count_and_keys_hold():
    _, tables = _generate(_schema())
    customers, orders = tables["customers"], tables["orders"]
    assert len(customers) == 1000 and len(orders) == 3000
    assert customers["customer_id"].is_unique and customers["email"].is_unique
    assert orders["order_id"].is_unique
    assert orders["customer_id"].isin(customers["customer_id"]).all()


def test_rows_repeat_under_fresh_keys():
    _, tables = _generate(_schema())
    customers = tables["customers"]
    repeated = customers.duplicated(subset=["name", "segment", "credit"]).sum()
    assert repeated >= 50 * 0.9


def test_near_duplicates_vary_numbers_only():
    _, tables = _generate(_schema(exact=False))
    customers = tables["customers"]
    assert customers["customer_id"].is_unique and len(customers) == 1000
    assert customers.duplicated(subset=["name", "segment"]).sum() >= 45
    assert customers["credit"].between(100, 5000).all()
    cents = customers["credit"] * 100
    assert ((cents - cents.round()).abs() < 1e-6).all()


def test_duplicate_rate_attests(tmp_path: Path):
    config, tables = _generate(_schema())
    for name, df in tables.items():
        df.to_parquet(tmp_path / f"{name}.parquet")
    attestation = attest(tmp_path, config, write=False)
    assert attestation.passed, [f["id"] for f in attestation.failures]


@pytest.mark.parametrize("seed", [0, 1])
def test_ml_preset_keeps_keys_unique(seed: int):
    schema = _schema(0.0)
    del schema["noise"]
    schema["seed"] = seed
    config = misata.load_schema(schema)
    from misata.presets import apply_preset

    config = apply_preset(config, "ml")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(config)
    assert len(tables["customers"]) == 1000
    assert tables["customers"]["customer_id"].is_unique
    assert tables["orders"]["order_id"].is_unique
