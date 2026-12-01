"""Duplicated records leave every exact aggregate declaration holding.

A copy overwrites a row with another row's values after the table's curves,
rates, shares and roll-ups were fitted. The columns an aggregate sums or
buckets by are kept as generated, like keys, so the declared totals still
hold; a ``duplicates`` subset that names one of them is refused.
"""

from __future__ import annotations

import copy
import warnings
from pathlib import Path

import pandas as pd
import pytest

import misata
from misata.attestation import attest
from misata.dynamics import exact_count
from misata.errors import InfeasibleSchema

pytest.importorskip("duckdb")

SCHEMA = {
    "__outcome_curves__": [{
        "table": "orders", "column": "amount", "time_column": "order_date",
        "time_unit": "month", "value_mode": "absolute", "start_date": "2024-01-01",
        "avg_transaction_value": 40.0,
        "curve_points": [{"month": 1, "target_value": 20000.0},
                         {"month": 2, "target_value": 26000.0},
                         {"month": 3, "target_value": 31000.0}]}],
    "__rate_curves__": [{
        "table": "orders", "column": "is_gift", "time_column": "order_date",
        "time_unit": "month", "rate_points": [{"period": "2024-02", "rate": 0.07}]}],
    "__group_shares__": [{"table": "lines", "measure": "price", "group_column": "cat",
                          "shares": {"a": 0.6, "b": 0.4}}],
    "customers": {
        "__rows__": 200,
        "customer_id": {"type": "integer", "primary_key": True},
        "spend": {"type": "float", "rollup": {"from_table": "orders", "fk": "customer_id",
                                              "agg": "sum", "column": "amount"}},
        "score": {"type": "float", "min": 0, "max": 100}},
    "orders": {
        "order_id": {"type": "integer", "primary_key": True},
        "customer_id": {"type": "foreign_key",
                        "foreign_key": {"table": "customers", "column": "customer_id"}},
        "amount": {"type": "float", "min": 0},
        "order_date": {"type": "date"},
        "shipped_on": {"type": "date", "after_column": "order_date",
                       "min_delta_days": 1, "max_delta_days": 5},
        "is_gift": {"type": "boolean"},
        "weight": {"type": "float", "min": 0.1, "max": 30},
        "channel": {"type": "categorical", "choices": ["web", "app"]}},
    "lines": {
        "__rows__": 3000,
        "line_id": {"type": "integer", "primary_key": True},
        "order_id": {"type": "foreign_key",
                     "foreign_key": {"table": "orders", "column": "order_id"}},
        "price": {"type": "float", "min": 1, "max": 100},
        "cat": {"type": "categorical", "choices": ["a", "b"]},
        "grams": {"type": "float", "min": 1, "max": 900}},
}


def _generate(schema: dict):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        config = misata.compat.from_dict_schema(schema, seed=5)
        return config, misata.generate_from_schema(config)


def _attests(config, tables, directory: Path) -> None:
    for name, df in tables.items():
        df.to_parquet(directory / f"{name}.parquet", index=False)
    result = attest(directory, config, write=False)
    assert result.passed, [f["id"] for f in result.failures]


def _reconciles(tables) -> None:
    spend = tables["orders"].groupby("customer_id")["amount"].sum()
    declared = tables["customers"].set_index("customer_id")["spend"].reindex(spend.index)
    assert (declared - spend).abs().max() < 0.01
    orders = tables["orders"]
    gap = (pd.to_datetime(orders["shipped_on"]) - pd.to_datetime(orders["order_date"])).dt.days
    assert gap.between(1, 5).all()
    lines = tables["lines"]
    shares = lines.groupby("cat")["price"].sum() / lines["price"].sum()
    assert shares.round(6).to_dict() == {"a": 0.6, "b": 0.4}


def test_noise_duplicate_rate_keeps_curves_and_rates(tmp_path: Path):
    schema = copy.deepcopy(SCHEMA)
    schema["__noise__"] = {"duplicate_rate": 0.1}
    config, tables = _generate(schema)
    _attests(config, tables, tmp_path)
    _reconciles(tables)
    orders = tables["orders"]
    assert orders.duplicated(subset=["weight", "channel"]).sum() >= 0.09 * len(orders)


@pytest.mark.parametrize("table", ["orders", "lines", "customers"])
def test_declared_duplicates_keep_every_aggregate(tmp_path: Path, table: str):
    schema = copy.deepcopy(SCHEMA)
    schema["__duplicates__"] = [{"table": table, "fraction": 0.1}]
    config, tables = _generate(schema)
    _attests(config, tables, tmp_path)
    _reconciles(tables)
    held = {"orders": ["order_id", "customer_id", "amount", "order_date", "shipped_on",
                       "is_gift"],
            "lines": ["line_id", "price", "cat"], "customers": ["customer_id", "spend"]}[table]
    df = tables[table]
    subset = [c for c in df.columns if c not in held]
    assert df.duplicated(subset=subset).sum() == exact_count(len(df), 0.1)


def test_subset_naming_an_aggregate_column_is_refused():
    schema = copy.deepcopy(SCHEMA)
    schema["__duplicates__"] = [{"table": "orders", "count": 10,
                                 "subset": ["amount", "channel"]}]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        config = misata.compat.from_dict_schema(schema, seed=5)
    conflicts = [c for c in misata.explain(config).conflicts
                 if c.kind == "duplicates_on_aggregate"]
    assert [c.where for c in conflicts] == ["orders.amount"]
    assert "outcome curve" in " ".join(conflicts[0].declarations)
    with pytest.raises(InfeasibleSchema, match="drop amount from the duplicates subset") as err:
        misata.generate_from_schema(config)
    assert [c.kind for c in err.value.conflicts] == ["duplicates_on_aggregate"]
