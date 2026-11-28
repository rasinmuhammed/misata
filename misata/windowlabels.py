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

from misata.schema import WINDOW_DURATION, WindowLabel

__all__ = [
    "apply_all_window_labels",
    "apply_window_labels",
    "event_mask",
    "is_duration",
    "same_window_label",
    "where_values",
    "window_delta",
    "window_label_tables",
    "window_sql",
]

_UNITS = {"m": "minutes", "h": "hours", "d": "days"}
_SQL_UNITS = {"m": "MINUTE", "h": "HOUR", "d": "DAY"}
_BOOLEAN_TEXT = {"true": True, "t": True, "1": True, "false": False, "f": False, "0": False}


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


def window_sql(window: Union[int, float, str]) -> str:
    """``window`` as a SQL term to add to a time: a numeric literal or a whitelisted interval."""
    if not is_duration(window):
        return repr(float(window)) if isinstance(window, float) else repr(int(window))
    match = WINDOW_DURATION.fullmatch(str(window))
    if match is None:
        raise ValueError(f"window {window!r} is neither a number nor a duration such as "
                         f"30m, 24h or 7d")
    return f"INTERVAL {int(match.group(1))} {_SQL_UNITS[match.group(2)]}"


def where_values(where: Optional[Mapping[str, Any]]) -> Dict[str, List[Any]]:
    """Each ``where`` column with the values it matches, a scalar read as a one-item list."""
    return {column: list(wanted) if isinstance(wanted, (list, tuple, set)) else [wanted]
            for column, wanted in (where or {}).items()}


def _as_column_value(column: pd.Series, value: Any) -> Any:
    """``value`` read as the column's type when it is text and the column is not.

    A rule binds event values as text, so ``"1"`` must match an integer flag
    and ``"true"`` a boolean one, exactly as SQL compares a typed column with
    a text literal.
    """
    if not isinstance(value, str):
        return value
    if pd.api.types.is_bool_dtype(column):
        return _BOOLEAN_TEXT.get(value.strip().lower(), value)
    if pd.api.types.is_numeric_dtype(column):
        try:
            return float(value)
        except ValueError:
            return value
    return value


def _text_as(column: pd.Series, accepted: list[Any]) -> np.ndarray:
    """Rows of a text ``column`` equal to a number or boolean of ``accepted``, read as that type.

    SQL compares a text column with a number or boolean literal by reading
    the text as the literal's type, so ``"1"`` equals ``1`` and ``"True"``
    equals ``true``; text that does not read as one matches nothing.
    """
    hit = np.zeros(len(column), dtype=bool)
    flags = [item for item in accepted if isinstance(item, (bool, np.bool_))]
    numbers = [item for item in accepted if isinstance(item, (int, float, np.number))
               and not isinstance(item, (bool, np.bool_))]
    if numbers:
        hit |= pd.to_numeric(column, errors="coerce").isin(numbers).to_numpy()
    if flags:
        read = column.astype("string").str.strip().str.lower().map(_BOOLEAN_TEXT)
        hit |= read.isin(flags).to_numpy(dtype=bool)
    return hit


def event_mask(events: pd.DataFrame, where: Optional[Mapping[str, Any]]) -> np.ndarray:
    """The rows of ``events`` that count as events: equality for a scalar, membership for a list.

    Each value is compared as SQL compares it with the column: text against
    a number or boolean column reads as that type, and a number or boolean
    against a text column reads the text as the value's type. A ``where``
    column the table lacks matches no row, and a missing value matches
    nothing, as ``= NULL`` matches nothing in SQL.
    """
    mask = np.ones(len(events), dtype=bool)
    for column, wanted in where_values(where).items():
        if column not in events.columns:
            return np.zeros(len(events), dtype=bool)
        values = events[column]
        accepted = [_as_column_value(values, item) for item in wanted if item is not None]
        matched = values.isin(accepted).to_numpy(dtype=bool, copy=True)
        if not (pd.api.types.is_bool_dtype(values) or pd.api.types.is_numeric_dtype(values)):
            matched |= _text_as(values, accepted)
        mask &= matched
    return mask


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


def _labels(table: pd.DataFrame, events: pd.DataFrame, spec: WindowLabel) -> np.ndarray:
    """1 where the row's entity has an event in ``[t, t + window]``, else 0, in row order.

    The next event at or after each row's time is found per entity with a
    forward as-of merge; the row is labelled when that event is within the
    window. A row with no time or entity, and an event with none, never
    match, as in SQL.
    """
    delta = window_delta(spec.window)
    temporal = isinstance(delta, pd.Timedelta)
    qualifying = events.loc[event_mask(events, spec.event.where)]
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


def apply_window_labels(table: pd.DataFrame, events: pd.DataFrame,
                        spec: WindowLabel) -> pd.DataFrame:
    """``table`` with ``spec.label_column`` set to 1 or 0, rows in their original order.

    The column is an integer 1 exactly when the entity's next qualifying
    event time ``e`` satisfies ``t <= e <= t + window``. ``events`` may be
    ``table`` itself. ``table`` is not modified.
    """
    out = table.copy()
    out[spec.label_column] = _labels(table, events, spec)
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
        tables[spec.table] = apply_window_labels(tables[spec.table], events, spec)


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
