"""``min_delta_days`` and ``max_delta_days`` bound a derived time inclusively.

One rule for ``relative_to`` (a parent's time) and ``after_column`` (a time
of the same row): the gap in whole days runs from the minimum to the
maximum, both included, so equal bounds mean exactly that gap. A minimum
above the maximum, or a ``relative_to`` that names no reachable parent
time, is refused before any row exists; generation never falls back to the
column's own range, which could place a child before its parent.
"""

from __future__ import annotations

import warnings

import pandas as pd
import pytest

import misata
from misata.errors import InfeasibleSchema
from misata.feasibility import find_conflicts


def _schema(kind: str, low: int, high: int, *, relative_to: str = "visits.visited_at",
            due_first: bool = False) -> dict:
    due = {"type": kind, "relative_to": relative_to, "min_delta_days": low,
           "max_delta_days": high}
    key = {"type": "foreign_key"}
    columns = {"followup_id": {"type": "int", "unique": True}}
    columns.update({"due": due, "visit_id": key} if due_first else {"visit_id": key, "due": due})
    return {"seed": 42, "tables": {
        "visits": {"rows": 200, "columns": {
            "visit_id": {"type": "int", "unique": True},
            "visited_at": {"type": "datetime", "start": "2024-01-01", "end": "2024-06-30"}}},
        "followups": {"rows": 2000, "columns": columns}},
        "relationships": [{"parent_table": "visits", "child_table": "followups",
                           "parent_key": "visit_id", "child_key": "visit_id"}]}


def _generate(schema: dict) -> dict:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return misata.generate_from_schema(schema)


def _gaps(tables: dict, kind: str) -> pd.Series:
    rows = tables["followups"].merge(tables["visits"], on="visit_id")
    due, base = pd.to_datetime(rows["due"]), pd.to_datetime(rows["visited_at"])
    if kind == "date":
        return (due.dt.normalize() - base.dt.normalize()).dt.days
    return (due - base) / pd.Timedelta(days=1)


@pytest.mark.parametrize("kind", ["date", "datetime"])
def test_equal_bounds_give_exactly_that_gap(kind: str):
    gaps = _gaps(_generate(_schema(kind, 1, 1)), kind)
    assert set(gaps) == {1}


@pytest.mark.parametrize("kind", ["date", "datetime"])
def test_maximum_is_reached(kind: str):
    gaps = _gaps(_generate(_schema(kind, 0, 2)), kind)
    assert gaps.ge(0).all() and gaps.le(2).all()
    if kind == "date":
        assert set(gaps) == {0, 1, 2}


def test_after_column_and_relative_to_share_the_rule():
    schema = {"seed": 3, "tables": {"claims": {"rows": 2000, "columns": {
        "claim_id": {"type": "int", "unique": True},
        "filed": {"type": "date", "start": "2024-01-01", "end": "2024-06-30"},
        "resolved": {"type": "date", "after_column": "filed", "min_delta_days": 2,
                     "max_delta_days": 2}}}}}
    claims = _generate(schema)["claims"]
    gaps = (pd.to_datetime(claims["resolved"]) - pd.to_datetime(claims["filed"])).dt.days
    assert set(gaps) == {2}


@pytest.mark.parametrize("schema", [
    _schema("date", 3, 1),
    {"seed": 1, "tables": {"claims": {"rows": 50, "columns": {
        "claim_id": {"type": "int", "unique": True},
        "filed": {"type": "date", "start": "2024-01-01", "end": "2024-06-30"},
        "resolved": {"type": "date", "after_column": "filed", "min_delta_days": 5,
                     "max_delta_days": 4}}}}},
], ids=["relative_to", "after_column"])
def test_minimum_above_maximum_is_refused(schema: dict):
    from misata.compat import from_dict_schema

    kinds = {c.kind for c in find_conflicts(from_dict_schema(schema))}
    assert "delta_days_inverted" in kinds
    with pytest.raises(InfeasibleSchema):
        _generate(schema)


@pytest.mark.parametrize("relative_to", ["visits.missing_at", "clinics.opened_at", "visited_at"])
def test_unreachable_parent_time_is_refused(relative_to: str):
    from misata.compat import from_dict_schema

    schema = _schema("date", 1, 3, relative_to=relative_to)
    kinds = {c.kind for c in find_conflicts(from_dict_schema(schema))}
    assert "relative_to_unreachable" in kinds
    with pytest.raises(InfeasibleSchema):
        _generate(schema)


def test_derived_time_declared_before_its_key_still_follows_the_parent():
    gaps = _gaps(_generate(_schema("date", 1, 3, due_first=True)), "date")
    assert gaps.between(1, 3).all()


def test_unknown_after_column_base_is_refused():
    schema = {"seed": 1, "tables": {"claims": {"rows": 5, "columns": {
        "claim_id": {"type": "int", "unique": True},
        "resolved": {"type": "date", "after_column": "filed"}}}}}
    with pytest.raises(InfeasibleSchema) as raised:
        _generate(schema)
    assert "after_column_unknown" in {c.kind for c in raised.value.conflicts}
