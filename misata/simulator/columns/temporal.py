"""Date, datetime and time-of-day columns."""

from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

from misata.curve_inheritance import resolve_inherits_curve_from
from misata.schema import Column
from misata.simulator._helpers import _NS_PER_DAY, _datetime_range_ns, _day_range
from misata.simulator._host import SimulatorHost


class TemporalColumns(SimulatorHost):
    """Calendar dates, timestamps and times of day."""

    def _generate_date(self, table_name: str, column: Column, size: int,
                       table_data: Optional[pd.DataFrame], params: Dict[str, Any]) -> Any:
        """Calendar days: relative to another column or the parent, inherited from a parent's curve, or uniform."""
        derived = self._after_column_times(params, table_data, size, table_name,
                                           column, date_only=True)
        if derived is not None:
            return derived

        derived = self._parent_relative_times(params, table_data, size, table_name, column,
                                              date_only=True)
        if derived is not None:
            return derived

        # Level-2 curve inheritance: ``inherits_curve_from: "parent_table.time_col"``
        # samples dates from the parent table's temporal density, so child row
        # timestamps cluster around the same periods as their parent rows.
        inherits_from = params.get("inherits_curve_from")
        if inherits_from:
            density_map = resolve_inherits_curve_from(inherits_from, self._parent_temporal_density)
            if density_map is not None:
                start = pd.to_datetime(params.get("start", "2020-01-01"))
                end = pd.to_datetime(params.get("end", "2024-12-31"))
                inherited_dates = density_map.sample_dates(size, self.rng, start=start, end=end)
                if len(inherited_dates) == size:
                    values = pd.to_datetime(inherited_dates)
                    # column.type == "date": a calendar day, not a
                    # timestamp, regardless of the parent's own density.
                    return pd.DatetimeIndex(values).normalize()

        start = pd.to_datetime(params.get("start", "2020-01-01"))
        end = pd.to_datetime(params.get("end", "2024-12-31"))

        first_day, after_last = _day_range(start, end)
        days = self.rng.integers(first_day, after_last, size=size)
        values = pd.to_datetime(days * _NS_PER_DAY)

        # This is the "date" branch, not "datetime": time-of-day shaping
        # (appointments on 15-minute grids, signups in waking hours) is for
        # genuine timestamps. A loan origination date reading
        # "2025-09-12 08:16:54" gives a synthetic file away, so normalize()
        # truncates to midnight, matching what "date" means everywhere else
        # in the schema. Activity dates still get the weekly rhythm their
        # semantics imply.
        return self._shape_activity_times(
            pd.DatetimeIndex(values).normalize(), table_name, column,
            start, end, date_only=True)

    def _generate_datetime(self, table_name: str, column: Column, size: int,
                           table_data: Optional[pd.DataFrame], params: Dict[str, Any]) -> Any:
        """Timestamps: relative to another column or the parent, or uniform and shaped to activity rhythms."""
        derived = self._after_column_times(params, table_data, size, table_name,
                                           column, date_only=False)
        if derived is None:
            derived = self._parent_relative_times(params, table_data, size, table_name,
                                                  column, date_only=False)
        if derived is not None:
            return derived
        start = pd.to_datetime(params.get("start", "2020-01-01"))
        end = pd.to_datetime(params.get("end", "2024-12-31"))
        start_int, end_int = _datetime_range_ns(start, end)
        random_ints = self.rng.integers(start_int, end_int, size=size)
        values = pd.to_datetime(random_ints)
        return self._shape_activity_times(
            values, table_name, column, start, end, date_only=False)

    def _generate_time(self, table_name: str, column: Column, size: int,
                       table_data: Optional[pd.DataFrame], params: Dict[str, Any]) -> np.ndarray:
        """Times of day as ``HH:MM:SS`` strings between ``start_hour`` and ``end_hour``."""
        start_hour = params.get("start_hour", 0)
        end_hour = params.get("end_hour", 24)
        hours = self.rng.integers(start_hour, end_hour, size=size)
        minutes = self.rng.integers(0, 60, size=size)
        seconds = self.rng.integers(0, 60, size=size)
        values = np.array([f"{h:02d}:{m:02d}:{s:02d}" for h, m, s in zip(hours, minutes, seconds, strict=True)])
        return values
