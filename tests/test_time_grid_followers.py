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
