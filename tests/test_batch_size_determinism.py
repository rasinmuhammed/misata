"""The rows depend on the schema, the seed and the version, never on how they are handed out.

Generation runs in fixed internal chunks; ``batch_size``, bounded memory and
``generate_stream`` only decide how the rows arrive. Every run writes the same
CSV and Parquet bytes.
"""

from __future__ import annotations

import warnings
from pathlib import Path

import pandas as pd
import pytest
from click.testing import CliRunner

import misata
from benchmarks import gauntlet
from misata.cli import main
from misata.simulator import DataSimulator
from misata.story_parser import StoryParser

SIZES = (997, 10_000, 10**9)


def _shop() -> dict:
    """Customers whose totals roll up from 25,000 orders shaped by a monthly curve,
    with an exact share of gift orders, and visits streamed batch by batch."""
    return {
        "__seed__": 5,
        "customers": {
            "__rows__": 3_000,
            "customer_id": {"type": "integer", "primary_key": True},
            "segment": {"type": "string", "enum": ["retail", "trade"], "weights": [0.8, 0.2]},
            "lifetime_value": {"type": "float", "rollup": {
                "from_table": "orders", "fk": "customer_id", "agg": "sum", "column": "amount"}},
        },
        "orders": {
            "__rows__": 25_000,
            "order_id": {"type": "integer", "primary_key": True},
            "customer_id": {"type": "foreign_key",
                            "foreign_key": {"table": "customers", "column": "customer_id"}},
            "amount": {"type": "float", "min": 5, "max": 900, "distribution": "lognormal"},
            "is_gift": {"type": "boolean", "exact_incidence": {"mode": "exact", "rate": 0.07}},
            "placed_at": {"type": "datetime", "min_date": "2024-01-01", "max_date": "2024-12-31"},
        },
        "visits": {
            "__rows__": 4_000,
            "visit_id": {"type": "integer", "primary_key": True},
            "customer_id": {"type": "foreign_key",
                            "foreign_key": {"table": "customers", "column": "customer_id"}},
            "pages": {"type": "integer", "min": 1, "max": 40},
        },
        "__outcome_curves__": [{
            "table": "orders", "column": "amount", "time_column": "placed_at",
            "time_unit": "month", "pattern_type": "growth", "value_mode": "relative",
            "start_date": "2024-01-01",
        }],
    }


def _mixed() -> dict:
    """Count, sum and mean roll-ups over a streamed child, a self-reference, a
    time grid, an ``after_column`` gap, a ``random()`` formula, exact incidence
    and declared duplicates."""
    return {
        "__seed__": 11,
        "__time_grids__": [{"table": "orders", "column": "placed_at", "minute_grid": 15}],
        "__duplicates__": [{"table": "events", "subset": ["kind", "score"], "count": 300}],
        "customers": {
            "__rows__": 12_000,
            "customer_id": {"type": "integer", "primary_key": True},
            "referrer_id": {"type": "foreign_key", "nullable": True,
                            "foreign_key": {"table": "customers", "column": "customer_id"}},
            "spend": {"type": "float", "rollup": {"from_table": "orders", "fk": "customer_id",
                                                  "agg": "sum", "column": "amount"}},
            "n": {"type": "integer", "rollup": {"from_table": "orders", "fk": "customer_id",
                                                "agg": "count"}},
            "avg": {"type": "float", "rollup": {"from_table": "orders", "fk": "customer_id",
                                                "agg": "mean", "column": "amount"}},
        },
        "orders": {
            "__rows__": 34_000,
            "order_id": {"type": "integer", "primary_key": True},
            "customer_id": {"type": "foreign_key", "foreign_key": {
                "table": "customers", "column": "customer_id", "min_children": 1}},
            "amount": {"type": "float", "min": 1, "max": 900, "distribution": "lognormal"},
            "tip": {"type": "float", "formula": "amount * random() * 0.2"},
            "is_gift": {"type": "boolean", "exact_incidence": {"mode": "exact", "rate": 0.07}},
            "placed_at": {"type": "datetime", "start": "2024-01-01", "end": "2024-12-31"},
            "shipped_at": {"type": "datetime", "after_column": "placed_at",
                           "min_delta_days": 1, "max_delta_days": 4},
        },
        "events": {
            "__rows__": 15_000,
            "event_id": {"type": "integer", "primary_key": True},
            "order_id": {"type": "foreign_key",
                         "foreign_key": {"table": "orders", "column": "order_id"}},
            "kind": {"type": "categorical", "choices": ["a", "b", "c"]},
            "score": {"type": "integer", "min": 1, "max": 5},
        },
    }


def _fintech():
    schema = StoryParser().parse("A fintech app with wallets, payments and transactions",
                                 default_rows=2_500)
    schema.seed = 42
    return schema


CASES = {
    "dict_rollups_and_curves": lambda: misata.load_schema(_shop()),
    "mixed_declarations": lambda: misata.load_schema(_mixed()),
    "fintech": _fintech,
    "gauntlet": gauntlet.build_schema,
}

#: Every way a run can hand its rows out: in memory or bounded, at a batch
#: size below, at and above the internal chunk, and through generate_stream.
RUNS = [*((bounded, size) for bounded in (False, True) for size in SIZES), ("stream", None)]


def _generate(schema, batch_size: int, bounded: bool = False) -> tuple[dict, dict]:
    batches: dict = {}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        if bounded == "stream":
            stream = misata.generate_stream(schema)
        else:
            stream = DataSimulator(schema, batch_size=batch_size).generate_all(
                bounded_memory=bounded)
        for table, frame in stream:
            batches.setdefault(table, []).append(frame)
    tables = {t: pd.concat(parts, ignore_index=True) for t, parts in batches.items()}
    return tables, {t: [len(p) for p in parts] for t, parts in batches.items()}


def _written(tables: dict, folder: Path) -> dict[str, bytes]:
    """The bytes of each table written as CSV and as Parquet."""
    folder.mkdir(parents=True)
    out = {}
    for name, frame in sorted(tables.items()):
        frame.to_csv(folder / f"{name}.csv", index=False)
        frame.to_parquet(folder / f"{name}.parquet", index=False)
        out[f"{name}.csv"] = (folder / f"{name}.csv").read_bytes()
        out[f"{name}.parquet"] = (folder / f"{name}.parquet").read_bytes()
    return out


@pytest.mark.parametrize("case", sorted(CASES))
def test_every_run_writes_the_same_bytes(case, tmp_path):
    reference = _written(_generate(CASES[case](), 10_000)[0], tmp_path / "reference")
    for bounded, size in RUNS:
        written = _written(_generate(CASES[case](), size, bounded)[0],
                           tmp_path / f"{bounded}-{size}")
        assert sorted(written) == sorted(reference)
        differ = [name for name in reference if written[name] != reference[name]]
        assert not differ, (bounded, size, differ)


def test_batches_follow_the_requested_size():
    _, sizes = _generate(misata.load_schema(_shop()), 997)
    streamed = [parts for parts in sizes.values() if len(parts) > 1]
    assert streamed
    for parts in streamed:
        assert all(n == 997 for n in parts[:-1]) and 0 < parts[-1] <= 997


def test_db_batch_size_does_not_change_the_csv_files(tmp_path):
    import yaml

    schema = tmp_path / "misata.yaml"
    assert CliRunner().invoke(main, ["init", "--output", str(schema)]).exit_code == 0
    doc = yaml.safe_load(schema.read_text())
    for spec in doc["tables"].values():
        spec["rows"] = 12_000
    schema.write_text(yaml.safe_dump(doc))
    outputs = []
    for extra in ([], ["--db-batch-size", "997"]):
        out = tmp_path / f"out{len(outputs)}"
        result = CliRunner().invoke(main, ["generate", "-c", str(schema), "-o", str(out),
                                           "--seed", "3", *extra])
        assert result.exit_code == 0, result.output
        outputs.append({p.name: p.read_bytes() for p in sorted(out.glob("*.csv"))})
    assert outputs[0] == outputs[1]
