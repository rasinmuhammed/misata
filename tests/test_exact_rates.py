"""Flat rates are exact over the whole table, whatever the batch size."""
from __future__ import annotations

import warnings

import math

import pandas as pd
import pytest

import misata

from misata import generate_from_schema
from misata.compat import from_dict_schema
from misata.simulator import DataSimulator


def round_half_up(x):
    return int(math.floor(x + 0.5))


def _flag_schema(rows, exact_incidence=None, flat_rate_curve=None, group_rates=None):
    flag = {"type": "boolean", "probability": 0.5}
    schema = {
        "users": {
            "__rows__": rows,
            "id": {"type": "integer", "primary_key": True},
            "signup_date": {"type": "date", "start": "2024-01-01", "end": "2024-12-31"},
            "arm": {"type": "string", "enum": ["a", "b"], "probabilities": [0.4, 0.6]},
            "flag": flag,
        }
    }
    if exact_incidence is not None:
        flag["exact_incidence"] = {"mode": "exact", "rate": exact_incidence}
    if group_rates is not None:
        flag["exact_incidence"] = {"mode": "exact", "group_by": "arm", "rates": group_rates}
    if flat_rate_curve is not None:
        schema["__rate_curves__"] = [{
            "table": "users", "column": "flag", "time_column": "signup_date",
            "time_unit": "month", "true_value": True,
            "rate_points": [{"period": "all", "rate": flat_rate_curve}],
        }]
    return schema


def _generate(schema, batch_size=10_000, seed=3):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        cfg = from_dict_schema(schema, seed=seed)
        sim = DataSimulator(cfg, batch_size=batch_size)
        frames = [df for name, df in sim.generate_all() if name == "users"]
    return pd.concat(frames, ignore_index=True)


@pytest.mark.parametrize("rows,rate,expected",
                         [(500, 0.12, 60), (25_000, 0.07, 1_750), (333, 0.07, 23)])
def test_exact_incidence_is_exact_over_the_table(rows, rate, expected):
    tables = generate_from_schema(from_dict_schema(_flag_schema(rows, exact_incidence=rate), seed=3))
    assert int(tables["users"]["flag"].sum()) == expected


def test_exact_incidence_exact_across_small_batches():
    users = _generate(_flag_schema(25_000, exact_incidence=0.07), batch_size=1_000)
    assert len(users) == 25_000
    assert int(users["flag"].sum()) == 1_750


def test_exact_incidence_rounding_does_not_accumulate_across_batches():
    users = _generate(_flag_schema(25_000, exact_incidence=0.0123), batch_size=1_000)
    assert int(users["flag"].sum()) == round_half_up(25_000 * 0.0123)


@pytest.mark.parametrize("rows,rate,expected", [(500, 0.12, 60), (12_345, 0.031, 383)])
def test_flat_rate_curve_is_exact_over_the_table(rows, rate, expected):
    tables = generate_from_schema(from_dict_schema(_flag_schema(rows, flat_rate_curve=rate), seed=42))
    assert int(tables["users"]["flag"].sum()) == expected


def test_flat_rate_curve_exact_across_small_batches():
    users = _generate(_flag_schema(5_000, flat_rate_curve=0.12), batch_size=700)
    assert int(users["flag"].sum()) == 600


def test_grouped_exact_incidence_is_exact_per_group_over_the_table():
    users = _generate(
        _flag_schema(25_000, group_rates={"a": 0.0123, "b": 0.5517}), batch_size=1_000)
    for group, rate in {"a": 0.0123, "b": 0.5517}.items():
        sub = users[users["arm"] == group]
        assert int(sub["flag"].sum()) == round_half_up(len(sub) * rate)


def test_state_does_not_leak_between_runs_on_one_simulator():
    cfg = from_dict_schema(_flag_schema(2_000, exact_incidence=0.1), seed=3)
    sim = DataSimulator(cfg, batch_size=500)
    for _ in range(2):
        users = pd.concat([df for n, df in sim.generate_all() if n == "users"])
        assert int(users["flag"].sum()) == 200


def _batches(schema, batch_size):
    cfg = from_dict_schema(schema, seed=3)
    sim = DataSimulator(cfg, batch_size=batch_size)
    return [df for name, df in sim.generate_all() if name == "users"]


@pytest.mark.parametrize("kind", ["exact_incidence", "flat_rate_curve"])
def test_each_batch_is_within_one_of_its_quota(kind):
    rate = 0.0123
    schema = _flag_schema(25_300, **{kind: rate})
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        batches = _batches(schema, 1_000)
    assert len(batches) == 26
    for df in batches:
        assert abs(int(df["flag"].sum()) - rate * len(df)) < 1
    assert sum(int(df["flag"].sum()) for df in batches) == round_half_up(25_300 * rate)


def test_tie_rounds_up():
    users = _generate(_flag_schema(10, exact_incidence=0.25))
    assert int(users["flag"].sum()) == 3


@pytest.mark.parametrize("kind", ["exact_incidence", "flat_rate_curve"])
def test_same_seed_gives_the_same_fingerprint(kind):
    schema = _flag_schema(3_000, **{kind: 0.07})
    prints = []
    for _ in range(2):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tables = generate_from_schema(from_dict_schema(schema, seed=11))
        prints.append(misata.fingerprint(tables)["__all__"])
    assert prints[0] == prints[1]


def test_whole_table_pass_is_exact_on_its_own_not_the_first_batch_share():
    # 2,500 planned rows in batches of 1,000: batch 0 owes 13 of the 31 total,
    # but a pass over a whole 1,000-row table owes round_half_up(1000 * rate).
    cfg = from_dict_schema(_flag_schema(2_500, exact_incidence=0.0123), seed=3)
    sim = DataSimulator(cfg, batch_size=1_000)
    key = ("users", "exact_incidence", "flag")
    assert sim._batch_quota(key, "users", 0.0123, 1_000, 0) == 13
    assert sim._batch_quota(key, "users", 0.0123, 1_000, None) == round_half_up(1_000 * 0.0123)
    assert sim._batch_quota(key, "users", 0.0123, 1_000, 1_000) == 12


@pytest.mark.parametrize("batch_size", [97, 1_000, 10_000])
def test_a_monthly_rate_anchor_is_exact_per_month_across_batches(batch_size):
    schema = _flag_schema(3_000)
    schema["__rate_curves__"] = [{
        "table": "users", "column": "flag", "time_column": "signup_date", "time_unit": "month",
        "true_value": True, "rate_points": [{"period": "2024-03", "rate": 0.07},
                                            {"period": "5", "rate": 0.13}],
    }]
    users = _generate(schema, batch_size=batch_size)
    months = pd.to_datetime(users["signup_date"]).dt.to_period("M").astype(str)
    for month, rate in (("2024-03", 0.07), ("2024-05", 0.13)):
        rows = users[months == month]
        assert int(rows["flag"].sum()) == round_half_up(rate * len(rows)), month
