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


#: Words pandas and NumPy read as the wall clock's day or moment.
_CLOCK_WORDS = ("today", "now")

#: Parameters that name a day of a date or datetime column's window.
_WINDOW_KEYS = ("start", "end", "min_date")


def names_clock(value: Any) -> bool:
    """True when ``value`` is a word that reads the wall clock ("today", "now")."""
    return isinstance(value, str) and value.strip().lower() in _CLOCK_WORDS


def resolve_clock_words(columns: dict[str, list[Any]]) -> None:
    """Replace each "today" or "now" a column declares with the day it means, in place.

    A date or datetime column's ``start``, ``end`` and ``min_date`` and any
    column's ``as_of`` take the end of their table's declared window
    (:func:`window_end`), so no reader of the schema ever hands the word to
    pandas, which would read the clock. ``max_date`` keeps the word, spelled
    ``today``: it is a clamp measured to the same day when the rows are drawn.
    """
    for table_columns in columns.values():
        today: str | None = None
        for column in table_columns or []:
            params = getattr(column, "distribution_params", None)
            if not params:
                continue
            keys = [k for k in _WINDOW_KEYS if getattr(column, "type", None) in ("date", "datetime")
                    and names_clock(params.get(k))]
            keys += ["as_of"] if names_clock(params.get("as_of")) else []
            if keys and today is None:
                today = window_end(table_columns).date().isoformat()
            for key in keys:
                params[key] = today
            if names_clock(params.get("max_date")):
                params["max_date"] = "today"


def window_end(columns: Iterable[Any]) -> pd.Timestamp:
    """The latest declared ``end`` among ``columns``' dates and datetimes, at midnight.

    :data:`REFERENCE_DATE` when none of them declares one.
    """
    ends = []
    for column in columns:
        end = (getattr(column, "distribution_params", None) or {}).get("end")
        # pandas reads "today" and "now" from the clock; they name no day.
        if getattr(column, "type", None) in ("date", "datetime") and end and not names_clock(end):
            try:
                ends.append(pd.Timestamp(end).normalize())
            except (TypeError, ValueError):
                continue
    return max(ends) if ends else reference_day()
