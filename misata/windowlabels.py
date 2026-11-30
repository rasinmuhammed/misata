"""Labels that say whether an entity's next event falls within a window ahead.

A window label marks each row of a table with 1 when an event of the same
entity happens in the closed interval ``[t, t + window]`` after the row's
time ``t``, and 0 otherwise. Churn within 30 days, fraud within a week and
failure within 24 cycles are all this shape, and the event row itself is
labelled, since its event falls at ``t``.

The label is computed once every other pass has run, from the timestamps the
dataset is written with, so it is exact by construction. It depends only on
the final rows of the two tables, never on how they were batched, so the same
seed gives the same labels at any batch size and when streamed.

Times are compared the way the certificate compares them: numbers as
numbers, and dates and datetimes as instants in UTC, a naive timestamp being
read as UTC already.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Set, Union

import numpy as np
import pandas as pd

from misata.schema import WINDOW_DURATION, Column, WindowLabel

__all__ = [
    "apply_all_window_labels",
    "apply_window_labels",
    "event_mask",
    "duration_sql",
    "is_duration",
    "same_window_label",
    "where_columns",
    "where_values",
    "window_delta",
    "window_label_tables",
    "window_sql",
]

_UNITS = {"m": "minutes", "h": "hours", "d": "days"}
_SQL_UNITS = {"m": "MINUTE", "h": "HOUR", "d": "DAY"}


def is_duration(window: Union[int, float, str]) -> bool:
    """Whether ``window`` is a duration such as ``24h`` rather than a number."""
    return isinstance(window, str)


def window_delta(window: Union[int, float, str]) -> Union[float, pd.Timedelta]:
    """How far ahead ``window`` reaches: a number as a float, a duration as a Timedelta.

    Raises:
        ValueError: ``window`` is text that is not a whole number of minutes,
            hours or days.
    """
    if not is_duration(window):
        return float(window)
    match = WINDOW_DURATION.fullmatch(str(window))
    if match is None:
        raise ValueError(f"window {window!r} is neither a number nor a duration such as "
                         f"30m, 24h or 7d")
    return pd.Timedelta(**{_UNITS[match.group(2)]: int(match.group(1))})


def duration_sql(duration: str) -> str:
    """A duration such as ``24h`` as a whitelisted SQL interval, ``INTERVAL 24 HOUR``.

    Raises:
        ValueError: ``duration`` is not a whole number of minutes, hours or
            days in ASCII digits.
    """
    match = WINDOW_DURATION.fullmatch(duration)
    if match is None:
        raise ValueError(f"window {duration!r} is neither a number nor a duration such as "
                         f"30m, 24h or 7d")
    return f"INTERVAL {int(match.group(1))} {_SQL_UNITS[match.group(2)]}"


def window_sql(window: Union[int, float, str]) -> str:
    """``window`` as a SQL term to add to a time: a numeric literal or a whitelisted interval."""
    if not is_duration(window):
        return repr(float(window)) if isinstance(window, float) else repr(int(window))
    return duration_sql(str(window))


def where_values(where: Optional[Mapping[str, Any]]) -> Dict[str, List[Any]]:
    """Each ``where`` column with the values it matches, a scalar read as a one-item list."""
    return {column: list(wanted) if isinstance(wanted, (list, tuple, set)) else [wanted]
            for column, wanted in (where or {}).items()}


def where_columns(config: Any, table: str) -> Dict[str, Column]:
    """The type each column of ``table`` a ``where`` can name is read as.

    A declared column is read as declared. A column a degradation writes has
    no column entry, so it is read as a number, or as text for its failure
    mode. Generation, the certificate and the implied rule all read event
    values through this one mapping.
    """
    columns: Dict[str, Column] = {}
    for spec in getattr(config, "degradations", None) or []:
        if spec.table == table:
            for name in spec.written_columns():
                kind = "text" if name == spec.failure_mode_column else "float"
                columns[name] = Column(name=name, type=kind)
    columns.update({column.name: column for column in config.get_columns(table)})
    return columns


def event_mask(events: pd.DataFrame, where: Optional[Mapping[str, Any]],
               declared: Optional[Mapping[str, Column]] = None) -> np.ndarray:
    """The rows of ``events`` that count as events: equality for a scalar, membership for a list.

    Values and rows are both read as each column's type in ``declared``
    (:func:`misata.conditions.rows_matching`), so ``"1"`` matches an
    integer column's 1 and a categorical choice ``1`` held as ``"1"``
    matches 1, as the certificate compares them. A column ``declared`` does
    not name is compared as written. A ``where`` column the table lacks
    matches no row, and a missing value matches nothing.
    """
    from misata.conditions import rows_matching

    return rows_matching(events, where or {}, declared)


def _times(values: pd.Series, temporal: bool) -> pd.Series:
    """Times as comparable values: UTC instants for a duration window, floats otherwise."""
    if temporal:
        instants = pd.to_datetime(values, utc=True, errors="coerce")
        return instants.astype("datetime64[ns, UTC]").reset_index(drop=True)
    return pd.to_numeric(values, errors="coerce").astype("float64").reset_index(drop=True)


def _entity_codes(rows: pd.Series, events: pd.Series) -> tuple[np.ndarray, np.ndarray]:
    """One integer code per entity across both tables; ``-1`` for a missing entity."""
    codes, _ = pd.factorize(pd.concat([rows, events], ignore_index=True))
    return codes[:len(rows)], codes[len(rows):]


def _labels(table: pd.DataFrame, events: pd.DataFrame, spec: WindowLabel,
            declared: Optional[Mapping[str, Column]]) -> np.ndarray:
    """1 where the row's entity has an event in ``[t, t + window]``, else 0, in row order.

    The next event at or after each row's time is found per entity with a
    forward as-of merge; the row is labelled when that event is within the
    window. A row with no time or entity, and an event with none, never
    match, as in SQL.
    """
    delta = window_delta(spec.window)
    temporal = isinstance(delta, pd.Timedelta)
    qualifying = events.loc[event_mask(events, spec.event.where, declared)]
    row_codes, event_codes = _entity_codes(table[spec.entity_key].reset_index(drop=True),
                                           qualifying[spec.event.entity_key]
                                           .reset_index(drop=True))
    left = pd.DataFrame({"entity": row_codes, "t": _times(table[spec.time_column], temporal),
                         "row": np.arange(len(table))})
    right = pd.DataFrame({"entity": event_codes,
                          "e": _times(qualifying[spec.event.time_column], temporal)})
    left = left[(left["entity"] >= 0) & left["t"].notna()].sort_values("t", kind="stable")
    right = right[(right["entity"] >= 0) & right["e"].notna()].sort_values("e", kind="stable")
    labels = np.zeros(len(table), dtype=np.int64)
    if left.empty or right.empty:
        return labels
    merged = pd.merge_asof(left, right, left_on="t", right_on="e", by="entity",
                           direction="forward", allow_exact_matches=True)
    hit = merged["e"].notna() & (merged["e"] <= merged["t"] + delta)
    labels[merged.loc[hit, "row"].to_numpy()] = 1
    return labels


def apply_window_labels(table: pd.DataFrame, events: pd.DataFrame, spec: WindowLabel,
                        declared: Optional[Mapping[str, Column]] = None) -> pd.DataFrame:
    """``table`` with ``spec.label_column`` set to 1 or 0, rows in their original order.

    The column is an integer 1 exactly when the entity's next qualifying
    event time ``e`` satisfies ``t <= e <= t + window``. ``events`` may be
    ``table`` itself. ``declared`` gives the types ``where`` values are
    read as (see :func:`where_columns`). ``table`` is not modified.
    """
    out = table.copy()
    out[spec.label_column] = _labels(table, events, spec, declared)
    return out


def window_label_tables(config: Any, present: Set[str]) -> Set[str]:
    """The tables a window label reads or writes, among ``present``; each is needed whole."""
    tables: Set[str] = set()
    for spec in getattr(config, "window_labels", None) or []:
        tables |= {spec.table, spec.event.table}
    return tables & present


def apply_all_window_labels(tables: Dict[str, pd.DataFrame], config: Any) -> None:
    """Write every declared window label onto ``tables``, in place, in declaration order.

    A label whose table is not among ``tables`` is not written. An event
    table with no rows labels every row 0.
    """
    for spec in getattr(config, "window_labels", None) or []:
        if spec.table not in tables:
            continue
        events = tables.get(spec.event.table)
        if events is None:
            events = pd.DataFrame(columns=[spec.event.entity_key, spec.event.time_column,
                                           *where_values(spec.event.where)])
        tables[spec.table] = apply_window_labels(tables[spec.table], events, spec,
                                                 where_columns(config, spec.event.table))


def _canonical_where(where: Optional[Mapping[str, Any]]) -> Dict[str, List[str]]:
    """``where`` with every value as sorted text, the form SQL compares it in."""
    return {column: sorted(_text(item) for item in values)
            for column, values in where_values(where).items()}


def _text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def same_window_label(a: WindowLabel, b: WindowLabel) -> bool:
    """Whether ``a`` and ``b`` write the same labels: equal but for how values are spelled.

    A window of ``24`` equals one of ``24.0``, and an event value ``1``
    equals ``"1"`` and ``[1]``; the description is not compared.
    """
    def key(spec: WindowLabel) -> tuple:
        event = spec.event
        return (spec.table, spec.time_column, spec.entity_key, spec.label_column,
                window_delta(spec.window), event.table, event.time_column,
                event.entity_key, _canonical_where(event.where))

    return key(a) == key(b)
