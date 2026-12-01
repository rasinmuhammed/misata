"""A formula that reads a roll-up holds on the rolled-up values.

Roll-ups run once every table is generated, after the per-batch formula
passes. A formula reading a roll-up target, directly or through another
formula, is computed again from the final totals, and a roll-up summing
such a formula column is computed again from it.
"""

from __future__ import annotations

import warnings

import numpy as np
import pytest

import misata


def _schema(**orders_extra) -> dict:
    orders = {
        "__rows__": 300,
        "order_id": {"type": "integer", "primary_key": True},
        "customer_id": {"type": "foreign_key",
                        "foreign_key": {"table": "customers", "column": "customer_id"}},
        "subtotal": {"type": "float", "rollup": {"from_table": "items", "fk": "order_id",
                                                 "agg": "sum", "column": "price"}},
        "tip": {"type": "float", "formula": "round(subtotal * 0.12, 2)"},
        "total": {"type": "float", "formula": "subtotal + tip"},
    }
    orders.update(orders_extra)
    return {
        "customers": {
            "__rows__": 60,
            "customer_id": {"type": "integer", "primary_key": True},
            "lifetime": {"type": "float", "rollup": {"from_table": "orders", "fk": "customer_id",
                                                     "agg": "sum", "column": "total"}}},
        "orders": orders,
        "items": {
            "__rows__": 900,
            "item_id": {"type": "integer", "primary_key": True},
            "order_id": {"type": "foreign_key",
                         "foreign_key": {"table": "orders", "column": "order_id"}},
            "price": {"type": "float", "min": 1, "max": 50, "decimals": 2}},
    }


def _generate(schema: dict, **kwargs):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        config = misata.compat.from_dict_schema(schema, seed=3)
        return misata.generate_from_schema(config, **kwargs)


def test_formula_reads_the_final_roll_up():
    tables = _generate(_schema())
    orders, items = tables["orders"], tables["items"]
    subtotal = items.groupby("order_id")["price"].sum().reindex(orders["order_id"]).fillna(0)
    assert np.allclose(orders["subtotal"], subtotal.to_numpy())
    assert np.allclose(orders["tip"], (orders["subtotal"] * 0.12).round(2))
    assert np.allclose(orders["total"], orders["subtotal"] + orders["tip"])


def test_roll_up_of_a_recomputed_formula_reconciles():
    tables = _generate(_schema())
    lifetime = tables["orders"].groupby("customer_id")["total"].sum()
    customers = tables["customers"].set_index("customer_id")["lifetime"]
    assert np.allclose(customers.reindex(lifetime.index), lifetime)


def test_nulls_drawn_for_a_formula_column_stay_null():
    tip = {"type": "float", "formula": "round(subtotal * 0.12, 2)", "null_rate": 0.2}
    tables = _generate(_schema(tip=tip))
    orders = tables["orders"]
    assert 30 <= orders["tip"].isna().sum() <= 90
    present = orders["tip"].notna()
    assert np.allclose(orders.loc[present, "tip"], (orders.loc[present, "subtotal"] * 0.12).round(2))


@pytest.mark.parametrize("bounded", [False, True])
def test_streamed_generation_agrees(bounded: bool):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        config = misata.compat.from_dict_schema(_schema(), seed=3)
        batches = {}
        from misata.simulator import DataSimulator

        for name, batch in DataSimulator(config).generate_all(bounded_memory=bounded):
            batches.setdefault(name, []).append(batch)
    import pandas as pd

    tables = {name: pd.concat(parts, ignore_index=True) for name, parts in batches.items()}
    lifetime = tables["orders"].groupby("customer_id")["total"].sum()
    customers = tables["customers"].set_index("customer_id")["lifetime"]
    assert np.allclose(customers.reindex(lifetime.index), lifetime)
    assert np.allclose(tables["orders"]["tip"], (tables["orders"]["subtotal"] * 0.12).round(2))


def test_composition_ranks_the_formula_after_the_roll_up():
    from misata.composition import writers_after

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        config = misata.compat.from_dict_schema(_schema(), seed=3)
    assert writers_after(config, "orders", "tip", "rollup") == ["formula"]
    assert writers_after(config, "orders", "total", "rollup") == ["formula"]
    assert writers_after(config, "items", "price", "rollup") == []


def _share_schema(levels: int = 1) -> dict:
    orders = {
        "__rows__": 30_000,
        "order_id": {"type": "integer", "primary_key": True},
        "customer_id": {"type": "foreign_key",
                        "foreign_key": {"table": "customers", "column": "customer_id"}},
        "amount": {"type": "float", "min": 1, "max": 500, "decimals": 2},
        "share": {"type": "float", "formula": "amount / @customers.spend"},
    }
    schema = {
        "__seed__": 5,
        "customers": {
            "__rows__": 2_000,
            "customer_id": {"type": "integer", "primary_key": True},
            "spend": {"type": "float", "rollup": {"from_table": "orders", "fk": "customer_id",
                                                  "agg": "sum", "column": "amount"}}},
        "orders": orders,
    }
    if levels > 1:
        schema["refunds"] = {
            "__rows__": 12_000,
            "refund_id": {"type": "integer", "primary_key": True},
            "order_id": {"type": "foreign_key",
                         "foreign_key": {"table": "orders", "column": "order_id"}},
            "order_share": {"type": "float", "formula": "@orders.share * 100"},
        }
    return schema


def _stream_tables(schema: dict, bounded: bool) -> dict:
    import pandas as pd

    from misata.simulator import DataSimulator

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        config = misata.compat.from_dict_schema(schema)
        parts: dict = {}
        if bounded is None:
            stream = misata.generate_stream(config)
        else:
            stream = DataSimulator(config).generate_all(bounded_memory=bounded)
        for name, batch in stream:
            parts.setdefault(name, []).append(batch)
    return {name: pd.concat(p, ignore_index=True) for name, p in parts.items()}


@pytest.mark.parametrize("bounded", [False, True, None], ids=["memory", "bounded", "stream"])
def test_a_cross_table_read_of_a_streamed_roll_up_is_final(bounded):
    tables = _stream_tables(_share_schema(levels=2), bounded)
    orders = tables["orders"]
    spend = tables["customers"].set_index("customer_id")["spend"]
    assert np.allclose(spend.reindex(orders.groupby("customer_id")["amount"].sum().index),
                       orders.groupby("customer_id")["amount"].sum())
    expected = orders["amount"] / orders["customer_id"].map(spend)
    assert np.allclose(orders["share"], expected)
    refunds = tables["refunds"]
    share = orders.set_index("order_id")["share"]
    assert np.allclose(refunds["order_share"], refunds["order_id"].map(share) * 100)
