"""Simulators that generate in small chunks.

Every pass runs on a chunk of ``DataSimulator.CHUNK_ROWS`` rows, whatever the
batch size. Tests of what carries across a chunk boundary (exact quotas,
coverage owed by later chunks, sinks appending chunk after chunk) shrink the
chunk so a small table crosses several.
"""

from typing import Any

from misata.simulator import DataSimulator


def chunked(schema: Any, rows: int, **kwargs: Any) -> DataSimulator:
    """A simulator that generates ``rows`` rows per chunk and yields batches of that size."""
    simulator = DataSimulator(schema, batch_size=rows, **kwargs)
    simulator.CHUNK_ROWS = rows
    return simulator
