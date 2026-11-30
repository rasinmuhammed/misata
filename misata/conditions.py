"""Parent conditions read as the column they name.

A relationship's ``filters`` and ``min_children_when`` name parent columns and
the values to match. Generation compares those values with the generated
rows and the certificate compares them in SQL, so both must read a value the
same way: ``"3"`` against an integer column is the integer 3 everywhere, and a
value the column's type cannot hold is refused rather than matching nothing
in one place and something in the other.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

import numpy as np
import pandas as pd

_INT_TEXT_SIGNS = ("+", "-")


def condition_values(value: Any) -> list[Any]:
    """The values a condition accepts: a list means any of them, a scalar just itself.

    Raises:
        ValueError: ``value`` is not a scalar or a non-empty list of scalars,
            or holds a NaN or infinite number.
    """
    values = list(value) if isinstance(value, (list, tuple, set)) else [value]
    if not values or not all(isinstance(v, (str, bool, int, float)) for v in values):
        raise ValueError(f"{value!r} is not a value or a non-empty list of values")
    if any(isinstance(v, float) and not math.isfinite(v) for v in values):
        raise ValueError(f"{value!r} holds a number that is not finite")
    return values


def _as_int(value: Any) -> int:
    if isinstance(value, bool):
        raise TypeError
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        digits = text[1:] if text[:1] in _INT_TEXT_SIGNS else text
        if not digits.isdigit():
            raise ValueError
        return int(text)
    return int(value)


def _as_float(value: Any) -> float:
    if isinstance(value, bool):
        raise TypeError
    number = float(value)
    if not math.isfinite(number):
        raise ValueError
    return number


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    raise ValueError


def _as_timestamp(value: Any, *, date_only: bool) -> Any:
    if isinstance(value, (bool, int, float)):
        raise TypeError
    stamp = pd.Timestamp(value)
    if stamp is pd.NaT:
        raise ValueError
    return stamp.normalize() if date_only else stamp


def _as_choice(value: Any, choices: list[Any]) -> Any:
    """The declared choice ``value`` spells, so ``"3"`` reads as the choice ``3``."""
    if value in choices:
        return value
    return next((c for c in choices if str(c) == str(value)), value)


_CONVERTERS = {
    "int": _as_int,
    "float": _as_float,
    "boolean": _as_bool,
    "date": lambda v: _as_timestamp(v, date_only=True),
    "datetime": lambda v: _as_timestamp(v, date_only=False),
    "text": lambda v: v if isinstance(v, str) else str(v),
}


def coerce_condition(column: Any, value: Any) -> list[Any]:
    """The values a condition on ``column`` accepts, each converted to the column's type.

    ``column`` is the declared :class:`~misata.schema.Column`, or None when the
    column is not declared (a lifecycle's state column, say), in which case
    the values are kept as written. Integers, floats, booleans, dates and
    timestamps are converted; a categorical value is read as the declared
    choice it spells; every other type keeps the value as written.

    Raises:
        ValueError: a value the column's type cannot hold, with the reason.
    """
    values = condition_values(value)
    if column is None:
        return values
    if column.type == "categorical":
        choices = (column.distribution_params or {}).get("choices")
        return [_as_choice(v, list(choices)) for v in values] if choices else values
    convert = _CONVERTERS.get(column.type)
    if convert is None:
        return values
    out = []
    for v in values:
        try:
            out.append(convert(v))
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{v!r} cannot be read as {column.type}") from None
    return out


def _bool_or_none(value: Any) -> Any:
    try:
        return _as_bool(value)
    except (TypeError, ValueError):
        return None


def coerce_column(column: Any, series: pd.Series) -> pd.Series:
    """``series`` read as ``column``'s declared type, the column side of a condition.

    Rows generated in this run already hold the declared type and come back
    unchanged. Rows read back from a database or a file may hold text, such
    as a date stored as ``'2025-01-02'``; they are converted so they compare
    with the condition's values as one type. A categorical value is read as
    the declared choice it spells, so a choice ``1`` held as ``"1"`` matches
    the condition value 1. A value that does not convert reads as missing
    and matches nothing. Types without a conversion in
    :func:`coerce_condition` are returned as they are.
    """
    kind = getattr(column, "type", None)
    if kind == "categorical":
        choices = (column.distribution_params or {}).get("choices")
        if not choices or (all(isinstance(c, str) for c in choices)
                           and not pd.api.types.is_numeric_dtype(series)):
            return series
        spelled = {str(c): c for c in reversed(list(choices))}
        return series.astype("string").map(spelled)
    if kind in ("date", "datetime"):
        stamps = (series if pd.api.types.is_datetime64_any_dtype(series)
                  else pd.to_datetime(series, errors="coerce"))
        return stamps.dt.normalize() if kind == "date" else stamps
    if kind in ("int", "float"):
        numeric = pd.api.types.is_numeric_dtype(series) and not pd.api.types.is_bool_dtype(series)
        return series if numeric else pd.to_numeric(series, errors="coerce")
    if kind == "boolean" and not pd.api.types.is_bool_dtype(series):
        return series.map(_bool_or_none)
    return series


def rows_matching(df: pd.DataFrame, conditions: Mapping[str, Any],
                  declared: Mapping[str, Any] | None = None) -> np.ndarray:
    """Which rows of ``df`` hold every value ``conditions`` names.

    A list, tuple or set means membership, so ``{"status": ["shipped",
    "completed"]}`` keeps rows in any of those states; a scalar means equality.
    Both sides are read as the column's declared type in ``declared``
    (:func:`coerce_condition`), so ``"1"`` matches an integer column's 1 and a
    date read back from a database as text matches the date it spells, the
    same way the certificate compares them. A value the type cannot hold is
    compared as written. A column ``df`` does not hold matches no row, so a
    condition that cannot be read never widens the set it restricts.
    """
    declared = declared or {}
    mask = np.ones(len(df), dtype=bool)
    for column, value in conditions.items():
        if column not in df.columns:
            return np.zeros(len(df), dtype=bool)
        spec = declared.get(column)
        try:
            values = coerce_condition(spec, value)
        except ValueError:
            values = None
        if values is not None:
            mask &= coerce_column(spec, df[column]).isin(values).to_numpy()
        elif isinstance(value, (list, tuple, set)):
            mask &= df[column].isin(list(value)).to_numpy()
        else:
            mask &= (df[column] == value).to_numpy()
    return mask
