"""A custom generator that declares what it reads keeps only that of its ancestors.

Without ``reads`` every ancestor of a table with a custom generator keeps all
its columns in memory, since the generator may read any of them; with it,
the ancestors keep the declared columns and what generation needs anyway,
and the rows are the same.
"""

import warnings

import numpy as np
import pandas as pd
import pytest

import misata
from misata.plugins import generator_reads
from misata.simulator import DataSimulator


def _tier(ctx):
    spend = ctx.parent("customers")["lifetime_value"].to_numpy()
    tier = np.where(spend > 1000, "gold", np.where(spend > 200, "silver", "bronze"))
    return np.where(ctx.rng.random(ctx.size) < 0.05, "gold", tier)


def _salary_band(ctx):
    accounts = ctx.parent("accounts")
    customers = ctx.tables["customers"].set_index("customer_id")
    salary = customers["monthly_salary"].reindex(accounts["customer_id"].to_numpy()).to_numpy()
    return np.where(salary > 5_000, "high", "standard")


misata.generator("tier_reading_all", _tier)
misata.generator("tier_reading_spend", _tier, reads=[("customers", "lifetime_value")])
misata.generator("band_reading_all", _salary_band)
misata.generator("band_reading_salary", _salary_band,
                 reads=["accounts.customer_id", "customers.monthly_salary"])


def _schema(tier: str, band: str) -> dict:
    wide = {f"note_{i}": {"type": "text", "text_type": "sentence"} for i in range(6)}
    return {
        "__seed__": 13,
        "customers": {
            "__rows__": 400,
            "customer_id": {"type": "integer", "primary_key": True},
            "lifetime_value": {"type": "float", "distribution": "lognormal", "mu": 5.5,
                               "sigma": 1.0},
            "monthly_salary": {"type": "float", "min": 1_000, "max": 12_000},
            "segment": {"type": "string", "enum": ["retail", "trade"]},
            **wide,
        },
        "accounts": {
            "__rows__": 600,
            "account_id": {"type": "integer", "primary_key": True},
            "customer_id": {"type": "foreign_key",
                            "foreign_key": {"table": "customers", "column": "customer_id"}},
            "nickname": {"type": "text", "text_type": "sentence"},
        },
        "orders": {
            "__rows__": 1_500,
            "order_id": {"type": "integer", "primary_key": True},
            "customer_id": {"type": "foreign_key",
                            "foreign_key": {"table": "customers", "column": "customer_id"}},
            "tier": {"type": "string", "generator": tier},
        },
        "credits": {
            "__rows__": 900,
            "credit_id": {"type": "integer", "primary_key": True},
            "account_id": {"type": "foreign_key",
                           "foreign_key": {"table": "accounts", "column": "account_id"}},
            "band": {"type": "string", "generator": band},
        },
    }


def _run(tier: str, band: str):
    simulator = DataSimulator(misata.load_schema(_schema(tier, band)))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        parts: dict = {}
        for table, frame in simulator.generate_all():
            parts.setdefault(table, []).append(frame)
    tables = {t: pd.concat(p, ignore_index=True) for t, p in parts.items()}
    return tables, simulator.context


def _bytes(frame: pd.DataFrame) -> int:
    return int(frame.memory_usage(deep=True).sum())


def test_declared_reads_prune_the_ancestors_and_keep_the_rows():
    full, kept_all = _run("tier_reading_all", "band_reading_all")
    lean, kept_read = _run("tier_reading_spend", "band_reading_salary")
    assert misata.fingerprint(lean)["__all__"] == misata.fingerprint(full)["__all__"]

    assert set(kept_all["customers"].columns) == set(full["customers"].columns)
    assert not {f"note_{i}" for i in range(6)} & set(kept_read["customers"].columns)
    assert {"customer_id", "lifetime_value", "monthly_salary"} <= set(
        kept_read["customers"].columns)
    assert "nickname" not in kept_read["accounts"].columns
    assert _bytes(kept_read["customers"]) * 3 < _bytes(kept_all["customers"])


def test_a_generator_without_reads_still_keeps_every_ancestor_column():
    _, kept = _run("tier_reading_spend", "band_reading_all")
    assert {f"note_{i}" for i in range(6)} <= set(kept["customers"].columns)
    assert "nickname" in kept["accounts"].columns


def test_reads_are_recorded_and_unknown_without_them():
    assert generator_reads("tier_reading_all") is None
    assert generator_reads("band_reading_salary") == frozenset(
        {("accounts", "customer_id"), ("customers", "monthly_salary")})


@pytest.mark.parametrize("reads", [["customers"], [("customers",)], ["a.b.c"], [42]])
def test_a_read_that_names_no_table_and_column_is_refused(reads):
    with pytest.raises(ValueError, match="table, column"):
        misata.generator("badly_declared", _tier, reads=reads)
