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


def _coupled_schema() -> dict:
    return {"__seed__": 3,
            "__noise__": {"mode": "custom", "duplicate_rate": 0.3, "exact_duplicates": False},
            "items": {
                "__rows__": 2000,
                "item_id": {"type": "integer", "primary_key": True},
                "price": {"type": "float", "min": 1, "max": 100, "decimals": 2},
                "total": {"type": "float", "formula": "price * 2"},
                "lo": {"type": "float", "min": 0, "max": 50},
                "hi": {"type": "float", "min": 50, "max": 51},
                "weight": {"type": "float", "min": 1, "max": 20, "decimals": 1},
                "listed_at": {"type": "datetime", "start": "2024-01-01", "end": "2024-06-30"},
                "sold_at": {"type": "datetime", "after_column": "listed_at",
                            "min_delta_days": 1, "max_delta_days": 3},
                "cat": {"type": "categorical", "choices": ["a", "b", "c"]},
                "__constraints__": [{"name": "lohi", "type": "inequality", "column_a": "lo",
                                     "operator": "<=", "column_b": "hi"}],
            }}


def test_near_duplicates_keep_every_row_rule():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        items = misata.generate_from_schema(misata.compat.from_dict_schema(_coupled_schema()))["items"]
    assert len(items) == 2000 and items["item_id"].is_unique
    assert ((items["total"] - items["price"] * 2).abs() < 1e-9).all()
    assert (items["lo"] <= items["hi"]).all()
    gap = (items["sold_at"] - items["listed_at"]).dt.total_seconds() / 86_400
    assert gap.between(1, 3).all()
    copied = items.duplicated(subset=["price", "total", "lo", "hi", "cat", "listed_at"], keep=False)
    assert copied.sum() >= 2 * 500
    moved = items[copied].duplicated(subset=["price", "total", "weight"], keep=False)
    assert (~moved).sum() > 0


def _people(rows: int, rate: float) -> dict:
    return {"__seed__": 9, "__noise__": {"mode": "custom", "duplicate_rate": rate},
            "people": {"__rows__": rows,
                       "person_id": {"type": "integer", "primary_key": True},
                       "name": {"type": "string", "text_type": "name"},
                       "score": {"type": "float", "min": 0, "max": 1000}}}


def _copies(rows: int, rate: float) -> int:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        people = misata.generate_from_schema(misata.compat.from_dict_schema(_people(rows, rate)))
    return int(people["people"].duplicated(subset=["name", "score"]).sum())


@pytest.mark.parametrize("rows, rate, expected", [
    (35_000, 5e-5, 2),        # 1.75 rows: two, not one per 10,000-row chunk
    (45_000, 5e-5, 2),        # 2.25 rows: two, not four rounded up chunk by chunk
    (25_000, 0.0001, 3),      # 2.5 rows, rounded half up across the table
    (30_000, 0.01, 300),
])
def test_the_duplicate_count_is_the_tables_rate(rows: int, rate: float, expected: int):
    assert _copies(rows, rate) == expected


def test_a_clamped_duplicate_rate_warns():
    from misata.exceptions import ConformanceWarning

    schema = _people(400, 0.8)
    with pytest.warns(ConformanceWarning, match="duplicate_rate"):
        misata.generate_from_schema(misata.compat.from_dict_schema(schema))
