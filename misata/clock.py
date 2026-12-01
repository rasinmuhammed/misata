"""The fixed day generation measures "now" against.

Generation never reads the wall clock, so the same schema and seed give the
same rows on any day. Whatever is measured to "today" (a tenure without an
``as_of``, a ``max_date: today`` clamp, a curve with no start date, a
preset's current-looking dates) is measured to the schema's own time window,
or to :data:`REFERENCE_DATE` when the schema declares none.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Iterable

import pandas as pd

#: The day relative windows end on, every template date ends by, and
#: generation measures "today" against when a schema declares no window.
REFERENCE_DATE: date = date(2024, 12, 31)


def reference_day() -> pd.Timestamp:
    """:data:`REFERENCE_DATE` as a midnight timestamp."""
    return pd.Timestamp(REFERENCE_DATE)


def window_end(columns: Iterable[Any]) -> pd.Timestamp:
    """The latest declared ``end`` among ``columns``' dates and datetimes, at midnight.

    :data:`REFERENCE_DATE` when none of them declares one.
    """
    ends = []
    for column in columns:
        end = (getattr(column, "distribution_params", None) or {}).get("end")
        # pandas reads "today" and "now" from the clock; they name no day.
        if (getattr(column, "type", None) in ("date", "datetime") and end
                and str(end).strip().lower() not in ("today", "now")):
            try:
                ends.append(pd.Timestamp(end).normalize())
            except (TypeError, ValueError):
                continue
    return max(ends) if ends else reference_day()
