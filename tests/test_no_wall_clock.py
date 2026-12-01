"""Generation reads no clock: the same schema and seed give the same rows on any day.

Each schema here measures something against "now": a tenure without an
``as_of``, a ``max_date: today`` clamp, an outcome curve whose dates have no
start, the dates a preset anchors and the HR template. Each is generated with
the clock held at two different days, and the fingerprints agree.
"""

from __future__ import annotations

import sys
import warnings
from pathlib import Path

import pandas as pd
import pytest

import misata
from misata.schema import Column, OutcomeCurve, SchemaConfig, Table

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from snapshot_goldens import fixed_clock  # noqa: E402

CLOCKS = ("2025-03-01T08:00:00", "2031-11-20T17:30:00")


def _fingerprints(build) -> set[str]:
    out = set()
    for clock in CLOCKS:
        with fixed_clock(clock), warnings.catch_warnings():
            warnings.simplefilter("ignore")
            out.add(misata.fingerprint(build())["__all__"])
    return out


def _staff(extra: dict) -> dict:
    return {"seed": 42, "tables": {"staff": {"rows": 300, "columns": {
        "staff_id": {"type": "int", "unique": True},
        "hired_on": {"type": "date", "start": "2015-01-01", "end": "2023-12-31"},
        **extra}}}}


def test_the_hr_template_is_the_same_on_any_day():
    assert len(_fingerprints(lambda: misata.generate(
        "An HR system with employees, payroll and hiring", rows=200, seed=42))) == 1


def test_tenure_without_as_of_ends_at_the_declared_window():
    schema = _staff({"tenure_years": {"type": "float", "date_diff_to": "hired_on",
                                      "max": 50, "decimals": 2}})
    assert len(_fingerprints(lambda: misata.generate_from_schema(schema))) == 1
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        df = misata.generate_from_schema(schema)["staff"]
    expected = ((pd.Timestamp("2023-12-31") - pd.to_datetime(df["hired_on"])).dt.days
                / 365.25).round(2)
    assert (df["tenure_years"] - expected).abs().max() < 1e-9


def test_a_today_clamp_is_the_same_on_any_day():
    def build():
        config = SchemaConfig(
            name="staff", seed=5,
            tables=[Table(name="staff", row_count=300)],
            columns={"staff": [
                Column(name="staff_id", type="int", unique=True),
                Column(name="hired_on", type="date",
                       distribution_params={"start": "2015-01-01", "end": "2023-12-31"}),
                Column(name="reviewed_on", type="date", distribution_params={
                    "after_column": "hired_on", "min_delta_days": 30, "max_delta_days": 900,
                    "max_date": "today"})]})
        return misata.generate_from_schema(config)
    assert len(_fingerprints(build)) == 1
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        df = build()["staff"]
    assert pd.to_datetime(df["reviewed_on"]).max() <= pd.Timestamp("2024-12-31")


def test_a_curve_without_a_start_is_the_same_on_any_day():
    def build():
        config = SchemaConfig(
            name="sales", seed=3,
            tables=[Table(name="sales", row_count=0)],
            columns={"sales": [Column(name="sale_id", type="int", unique=True),
                               Column(name="amount", type="float"),
                               Column(name="sold_at", type="datetime")]},
            outcome_curves=[OutcomeCurve(
                table="sales", column="amount", time_column="sold_at",
                value_mode="absolute", avg_transaction_value=50.0,
                curve_points=[{"month": 1, "target_value": 5000.0},
                              {"month": 2, "target_value": 6000.0}])])
        return misata.generate_from_schema(config)
    assert len(_fingerprints(build)) == 1


@pytest.mark.parametrize("preset", ["demo", "eval"])
def test_a_preset_is_the_same_on_any_day(preset: str):
    schema = _staff({"left_on": {"type": "date", "start": "2016-01-01", "end": "2024-06-30"}})
    assert len(_fingerprints(lambda: misata.generate_from_schema(schema, preset=preset))) == 1


def test_a_preset_ends_dates_on_the_reference_day_or_the_day_named():
    from misata.presets import apply_preset

    schema = misata.load_schema(_staff({}))
    ends = {None: "2024-12-31", "2027-03-15": "2027-03-15"}
    for today, end in ends.items():
        shifted = apply_preset(schema, "demo", today=today)
        hired = next(c for c in shifted.get_columns("staff") if c.name == "hired_on")
        assert hired.distribution_params["end"] == end


@pytest.mark.parametrize("column", [
    {"type": "date", "start": "2024-01-01", "end": "today"},
    {"type": "datetime", "start": "2024-06-01", "end": "now"},
    {"type": "date", "min_date": "2024-01-01", "max_date": "Today"},
    {"type": "datetime", "start": "today", "end": "2025-06-30"},
    {"type": "float", "date_diff_to": "hired_on", "as_of": "today", "max": 50, "decimals": 2},
], ids=["date_end_today", "datetime_end_now", "max_date_today", "start_today", "as_of_today"])
def test_today_in_a_declared_window_is_the_same_on_any_day(column: dict):
    schema = _staff({"other": column})
    assert len(_fingerprints(lambda: misata.generate_from_schema(schema))) == 1


def test_today_in_a_window_is_the_end_of_the_tables_declared_window():
    from misata.compat import from_dict_schema

    config = from_dict_schema({"staff": {
        "__rows__": 10,
        "staff_id": {"type": "integer", "primary_key": True},
        "hired_on": {"type": "date", "start": "2015-01-01", "end": "2023-12-31"},
        "left_on": {"type": "date", "start": "2016-01-01", "end": "today"}}})
    left = next(c for c in config.get_columns("staff") if c.name == "left_on")
    assert left.distribution_params["end"] == "2023-12-31"
    alone = from_dict_schema({"t": {"__rows__": 10,
                                    "d": {"type": "datetime", "start": "now", "end": "now"}}})
    params = alone.get_columns("t")[0].distribution_params
    assert params["start"] == params["end"] == "2024-12-31"
