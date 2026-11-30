"""UUID, JSON and array columns."""

from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

from misata.schema import Column
from misata.simulator.columns._host import ColumnHost


class StructuredColumns(ColumnHost):
    """Identifiers and nested values."""

    def _random_uuids(self, column: Column, size: int) -> np.ndarray:
        """Version-4 UUIDs drawn from the simulator's generator, distinct when the column is unique."""
        import uuid as _uuid
        if column.unique:
            return self._generate_unique_text("uuid", size)
        return np.array([str(_uuid.UUID(bytes=self.rng.bytes(16), version=4)) for _ in range(size)])

    def _generate_uuid(self, table_name: str, column: Column, size: int,
                       table_data: Optional[pd.DataFrame], params: Dict[str, Any]) -> np.ndarray:
        return self._random_uuids(column, size)

    def _generate_json(self, table_name: str, column: Column, size: int,
                       table_data: Optional[pd.DataFrame], params: Dict[str, Any]) -> np.ndarray:
        """JSON objects and arrays, serialised compactly.

        Built from declared fields and items, each generated through
        ``generate_column``, so an ``email`` field is a real email and a
        ``city`` field a real city; nesting recurses.
        """
        values = self._generate_nested(table_name, column, size, table_data)
        import json as _json
        return np.array([_json.dumps(v, separators=(",", ":"), ensure_ascii=False,
                                     default=str) for v in values], dtype=object)
