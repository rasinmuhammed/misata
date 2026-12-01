"""The rows depend on the schema, the seed and the version, never on the batch size.

Generation runs in fixed internal chunks; ``batch_size`` only decides how the
rows are handed out.
"""

from __future__ import annotations

import warnings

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


def _fintech():
    schema = StoryParser().parse("A fintech app with wallets, payments and transactions",
                                 default_rows=2_500)
    schema.seed = 42
    return schema


CASES = {
    "dict_rollups_and_curves": lambda: misata.load_schema(_shop()),
    "fintech": _fintech,
    "gauntlet": gauntlet.build_schema,
}


def _generate(schema, batch_size: int) -> tuple[dict, dict]:
    batches: dict = {}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for table, frame in DataSimulator(schema, batch_size=batch_size).generate_all():
            batches.setdefault(table, []).append(frame)
    tables = {t: pd.concat(parts, ignore_index=True) for t, parts in batches.items()}
    return tables, {t: [len(p) for p in parts] for t, parts in batches.items()}


@pytest.mark.parametrize("case", sorted(CASES))
def test_every_batch_size_gives_the_same_rows(case):
    fingerprints = {size: misata.fingerprint(_generate(CASES[case](), size)[0])["__all__"]
                    for size in SIZES}
    assert len(set(fingerprints.values())) == 1, fingerprints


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
