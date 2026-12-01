"""A time grid moves a column's ``after_column`` followers with it.

A ``date`` follower counts its gap in calendar days from its base's day, so
when the grid carries a datetime past midnight the follower moves by the
days its base's day moved, and the declared gap holds on every row.
"""

from __future__ import annotations

import warnings

import pandas as pd
import pytest

import misata


def _appointments(follower: dict, grid: dict | None = None) -> pd.DataFrame:
    schema = {"seed": 42, "tables": {"appointments": {"rows": 3000, "columns": {
        "appointment_id": {"type": "int", "unique": True},
        "slot": {"type": "datetime", "start": "2024-01-01", "end": "2024-06-30"},
        "reminder_on": follower,
        "follow_up_on": {"type": "date", "after_column": "reminder_on",
                         "min_delta_days": 2, "max_delta_days": 2}}}}}
    if grid is not None:
        schema["time_grids"] = [{"table": "appointments", "column": "slot", **grid}]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return misata.generate_from_schema(misata.load_schema(schema))["appointments"]


def _days(later: pd.Series, earlier: pd.Series) -> pd.Series:
    return (pd.to_datetime(later).dt.normalize() - pd.to_datetime(earlier).dt.normalize()).dt.days


@pytest.mark.parametrize("grid", [{"minute_grid": 60, "hours": [9, 17]}, {"minute_grid": 45}])
def test_a_date_follower_keeps_its_gap_under_a_grid(grid: dict):
    df = _appointments({"type": "date", "after_column": "slot",
                        "min_delta_days": 1, "max_delta_days": 1}, grid)
    assert set(_days(df["reminder_on"], df["slot"])) == {1}
    assert set(_days(df["follow_up_on"], df["reminder_on"])) == {2}
    times = pd.to_datetime(df["slot"])
    assert ((times.dt.hour * 60 + times.dt.minute) % grid["minute_grid"] == 0).all()


def test_a_datetime_follower_keeps_its_gap_under_a_grid():
    df = _appointments({"type": "datetime", "after_column": "slot",
                        "min_delta_days": 1, "max_delta_days": 3},
                       {"minute_grid": 60, "hours": [9, 17]})
    gap = (pd.to_datetime(df["reminder_on"]) - pd.to_datetime(df["slot"])) / pd.Timedelta(days=1)
    assert gap.between(1, 3).all()



def test_no_overlap_carries_a_date_follower_of_the_start():
    from misata.intervals import apply_no_overlap

    schema = {"tables": {"shifts": {"rows": 2, "columns": {
        "nurse": {"type": "categorical", "choices": ["a"]},
        "starts_at": {"type": "datetime"},
        "ends_at": {"type": "datetime"},
        "paid_on": {"type": "date", "after_column": "starts_at",
                    "min_delta_days": 3, "max_delta_days": 3}}}},
        "no_overlap": [{"table": "shifts", "key": "nurse", "start": "starts_at",
                        "end": "ends_at"}]}
    config = misata.load_schema(schema)
    shifts = pd.DataFrame({
        "nurse": ["a", "a"],
        "starts_at": pd.to_datetime(["2024-01-01 20:00", "2024-01-01 22:00"]),
        "ends_at": pd.to_datetime(["2024-01-02 03:00", "2024-01-01 23:00"]),
        "paid_on": pd.to_datetime(["2024-01-04", "2024-01-04"])})
    tables = {"shifts": shifts}
    apply_no_overlap(tables, config.no_overlap[0], config)
    out = tables["shifts"]
    assert out["starts_at"].tolist() == [pd.Timestamp("2024-01-01 20:00"),
                                         pd.Timestamp("2024-01-02 03:00")]
    assert out["ends_at"].iloc[1] == pd.Timestamp("2024-01-02 04:00")
    assert set(_days(out["paid_on"], out["starts_at"])) == {3}


def test_the_certificate_checks_after_column_gaps(tmp_path):
    from misata.attestation import attest

    schema = {"seed": 42, "tables": {"appointments": {"rows": 500, "columns": {
        "appointment_id": {"type": "int", "unique": True},
        "slot": {"type": "datetime", "start": "2024-01-01", "end": "2024-06-30"},
        "reminder_on": {"type": "date", "after_column": "slot",
                        "min_delta_days": 1, "max_delta_days": 1},
        "seen_at": {"type": "datetime", "after_column": "slot",
                    "min_delta_days": 0, "max_delta_days": 2}}}},
        "time_grids": [{"table": "appointments", "column": "slot", "minute_grid": 60,
                        "hours": [9, 17]}]}
    config = misata.load_schema(schema)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        df = misata.generate_from_schema(config)["appointments"]
    df.to_csv(tmp_path / "appointments.csv", index=False)
    result = attest(tmp_path, config, write=False)
    assert result.passed
    ids = {i["id"] for i in result.statement["predicate"]["invariants"]}
    assert {"appointments.reminder_on.after_column", "appointments.seen_at.after_column"} <= ids
    df.loc[0, "reminder_on"] = pd.to_datetime(df.loc[0, "slot"]).normalize() + pd.Timedelta(days=2)
    df.loc[1, "seen_at"] = pd.to_datetime(df.loc[1, "slot"]) + pd.Timedelta(days=2, seconds=1)
    df.to_csv(tmp_path / "appointments.csv", index=False)
    failed = attest(tmp_path, config, write=False)
    assert {f["id"] for f in failed.failures} == {"appointments.reminder_on.after_column",
                                                  "appointments.seen_at.after_column"}


def _gridded_follower(min_delta: float, max_delta: float, seconds: str = "zero"):
    schema = {"seed": 42, "tables": {"orders": {"rows": 3000, "columns": {
        "order_id": {"type": "int", "unique": True},
        "placed_at": {"type": "datetime", "start": "2024-01-01", "end": "2024-06-30"},
        "shipped_at": {"type": "datetime", "after_column": "placed_at",
                       "min_delta_days": min_delta, "max_delta_days": max_delta},
        "delivered_at": {"type": "datetime", "after_column": "shipped_at",
                         "min_delta_days": 1, "max_delta_days": 2}}}},
        "time_grids": [{"table": "orders", "column": "shipped_at", "minute_grid": 60,
                        "hours": [9, 17], "seconds": seconds}]}
    return misata.load_schema(schema)


@pytest.mark.parametrize("seconds", ["zero", "uniform"])
def test_a_grid_on_a_follower_keeps_it_inside_its_gap(seconds: str, tmp_path):
    from misata.attestation import attest

    config = _gridded_follower(0, 1, seconds)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        df = misata.generate_from_schema(config)["orders"]
    gap = (pd.to_datetime(df["shipped_at"]) - pd.to_datetime(df["placed_at"])) / pd.Timedelta(days=1)
    assert gap.between(0, 1).all(), int((~gap.between(0, 1)).sum())
    times = pd.to_datetime(df["shipped_at"])
    assert (times.dt.minute == 0).all() and times.dt.hour.between(9, 16).all()
    later = (pd.to_datetime(df["delivered_at"]) - times) / pd.Timedelta(days=1)
    assert later.between(1, 2).all()
    df.to_parquet(tmp_path / "orders.parquet")
    result = attest(tmp_path, config, write=False)
    assert result.passed, [f["id"] for f in result.failures]
    ids = {i["id"] for i in result.statement["predicate"]["invariants"]}
    assert {"orders.shipped_at.after_column", "orders.delivered_at.after_column"} <= ids


def test_a_grid_on_a_follower_with_no_slot_in_its_gap_is_refused():
    from misata.feasibility import find_conflicts

    config = _gridded_follower(0, 0.25)
    conflicts = [c for c in find_conflicts(config) if c.kind == "time_grid_outside_gap"]
    assert [c.where for c in conflicts] == ["orders.shipped_at"]


def test_every_after_column_gap_left_out_is_named(tmp_path):
    from misata.attestation import attest

    schema = {"seed": 3, "tables": {"t": {"rows": 200, "columns": {
        "t_id": {"type": "int", "unique": True},
        "opened_at": {"type": "datetime", "start": "2024-01-01", "end": "2024-06-30"},
        "closed_at": {"type": "datetime", "after_column": "opened_at",
                      "min_delta_days": 0, "max_delta_days": 30, "max_date": "today"},
        "noted_at": {"type": "datetime", "after_column": "opened_at",
                     "min_delta_days": 0, "max_delta_days": 3}}}},
        "missingness": [{"table": "t", "column": "noted_at", "rate": 0.1}]}
    config = misata.load_schema(schema)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        df = misata.generate_from_schema(config)["t"]
    df.to_parquet(tmp_path / "t.parquet")
    result = attest(tmp_path, config, write=False)
    certified = {i["id"] for i in result.statement["predicate"]["invariants"]}
    skipped = {s["id"]: s["reason"] for s in result.skipped}
    for column in ("closed_at", "noted_at"):
        claim = f"t.{column}.after_column"
        assert (claim in certified) != (claim in skipped), claim
    assert "t.closed_at.after_column" in skipped
