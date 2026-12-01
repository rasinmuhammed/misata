"""A declared date range includes its end day.

A ``date`` column draws whole days from ``start`` to ``end``, both included;
a ``datetime`` column whose ``end`` is a midnight draws through the end of
that day, as the activity rhythms already read it, and one whose ``end``
carries a time draws up to that instant.
"""

from __future__ import annotations

import warnings

import pandas as pd

import misata


def _table(**columns) -> pd.DataFrame:
    schema = {"__seed__": 1, "t": {"__rows__": 20_000,
                                   "id": {"type": "integer", "primary_key": True}, **columns}}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return misata.generate_from_schema(misata.compat.from_dict_schema(schema))["t"]


def test_a_date_range_includes_its_end_day():
    t = _table(d={"type": "date", "start": "2024-01-01", "end": "2024-01-10"},
               d2={"type": "date", "min_date": "2024-01-01", "max_date": "2024-01-10"})
    for column in ("d", "d2"):
        days = pd.to_datetime(t[column])
        assert days.min() == pd.Timestamp("2024-01-01")
        assert days.max() == pd.Timestamp("2024-01-10")
        assert days.dt.normalize().nunique() == 10
        assert (days.dt.normalize().value_counts() > 1_500).all()


def test_a_datetime_range_ending_at_midnight_covers_the_end_day():
    t = _table(dt={"type": "datetime", "start": "2024-01-01", "end": "2024-01-10",
                   "time_profile": "uniform"})
    times = pd.to_datetime(t["dt"])
    assert times.min() >= pd.Timestamp("2024-01-01")
    assert times.max() < pd.Timestamp("2024-01-11")
    assert (times.dt.normalize() == pd.Timestamp("2024-01-10")).sum() > 1_500


def test_a_datetime_range_ending_at_an_instant_stops_there():
    t = _table(dt={"type": "datetime", "start": "2024-01-01", "end": "2024-01-10 12:00",
                   "time_profile": "uniform"})
    times = pd.to_datetime(t["dt"])
    assert times.max() <= pd.Timestamp("2024-01-10 12:00")
    assert (times >= pd.Timestamp("2024-01-10")).sum() > 500


def test_a_single_day_range_is_that_day():
    t = _table(d={"type": "date", "start": "2024-03-05", "end": "2024-03-05"},
               dt={"type": "datetime", "start": "2024-03-05", "end": "2024-03-05",
                   "time_profile": "uniform"})
    assert set(pd.to_datetime(t["d"])) == {pd.Timestamp("2024-03-05")}
    assert set(pd.to_datetime(t["dt"]).dt.normalize()) == {pd.Timestamp("2024-03-05")}
