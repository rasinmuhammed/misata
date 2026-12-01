"""A duplicated parent keeps the columns its children were placed against.

Duplicates overwrite a row with another row's values after the children are
generated. A child's time ``relative_to`` its parent, and the span temporal
eligibility holds a child inside, are read off the parent row, so those
parent columns are kept as generated, like keys: a copy never moves a time
a child already depends on.
"""

from __future__ import annotations

import warnings
from pathlib import Path

import pandas as pd
import pytest

import misata
from misata.attestation import attest
from misata.dynamics import exact_count, held_columns

pytest.importorskip("duckdb")


def _schema() -> dict:
    return {
        "__seed__": 21,
        "accounts": {
            "__rows__": 300,
            "account_id": {"type": "integer", "primary_key": True},
            "opened": {"type": "date", "min": "2023-01-01", "max": "2024-06-30"},
            "closed": {"type": "date", "min": "2024-03-01", "max": "2026-12-31"},
            "tier": {"type": "categorical", "choices": ["basic", "plus", "premier"]},
            "limit": {"type": "float", "min": 500, "max": 20_000},
        },
        "txns": {
            "__rows__": 3_000,
            "txn_id": {"type": "integer", "primary_key": True},
            "at": {"type": "date", "min": "2024-01-01", "max": "2024-12-31"},
            "account_id": {"type": "foreign_key",
                           "foreign_key": {"table": "accounts", "column": "account_id"}},
        },
        "projects": {
            "__rows__": 120,
            "project_id": {"type": "integer", "primary_key": True},
            "start_date": {"type": "date", "min": "2022-01-01", "max": "2023-12-31"},
            "kind": {"type": "categorical", "choices": ["audit", "build", "support"]},
            "budget": {"type": "float", "min": 1_000, "max": 90_000},
        },
        "timesheets": {
            "__rows__": 2_000,
            "entry_id": {"type": "integer", "primary_key": True},
            "project_id": {"type": "foreign_key",
                           "foreign_key": {"table": "projects", "column": "project_id"}},
            "date": {"type": "date", "relative_to": "projects.start_date",
                     "min_delta_days": 0, "max_delta_days": 90},
        },
        "__relationships__": [{"parent_table": "accounts", "parent_key": "account_id",
                               "child_table": "txns", "child_key": "account_id",
                               "parent_time": "opened", "parent_end": "closed",
                               "child_time": "at"}],
        "__duplicates__": [{"table": "accounts", "fraction": 0.2, "keys": ["account_id"]},
                           {"table": "projects", "fraction": 0.2, "keys": ["project_id"]}],
    }


def _generate():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        config = misata.load_schema(_schema())
        return config, misata.generate_from_schema(config)


def test_the_parent_times_children_read_are_held():
    config, _ = _generate()
    assert {"opened", "closed"} <= held_columns(config, "accounts")
    assert "start_date" in held_columns(config, "projects")
    assert not {"tier", "limit"} & held_columns(config, "accounts")


def test_children_stay_inside_their_duplicated_parents(tmp_path: Path):
    config, tables = _generate()
    txns = tables["txns"].merge(tables["accounts"], on="account_id")
    at = pd.to_datetime(txns["at"])
    assert (at >= pd.to_datetime(txns["opened"])).all()
    assert (at <= pd.to_datetime(txns["closed"])).all()

    sheets = tables["timesheets"].merge(tables["projects"], on="project_id")
    gap = (pd.to_datetime(sheets["date"]) - pd.to_datetime(sheets["start_date"])).dt.days
    assert gap.between(0, 90).all()

    for table in ("accounts", "projects"):
        frame = tables[table]
        compared = [c for c in frame.columns
                    if c not in held_columns(config, table) and not c.endswith("_id")]
        assert frame.duplicated(subset=compared).sum() >= exact_count(len(frame), 0.2)

    for name, frame in tables.items():
        frame.to_parquet(tmp_path / f"{name}.parquet", index=False)
    result = attest(tmp_path, config, write=False)
    assert result.passed, [f["id"] for f in result.failures]
