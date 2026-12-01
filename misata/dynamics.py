"""How data behaves over time and where it goes missing.

Five declarations, each enforced exactly and each re-checked independently by
``coherence_audit``:

- :class:`~misata.schema.CohortRetention` — of the entities in a cohort, exactly
  this fraction are active k periods later. The most-quoted invariant in SaaS
  and ecommerce analytics, so the cohort query every analyst runs first returns
  the shape that was declared.
- :class:`~misata.schema.Missingness` — values go missing *for a reason*
  (MNAR). A flat null rate produces MCAR, the one pattern real data almost
  never has, and the difference is what breaks models in production.
- :class:`~misata.schema.LateArrival` — some events land in a later period than
  they happened. Every incremental model assumes this does not happen; every
  production system does it.

- :class:`~misata.schema.TimeGrid` — a timestamp lands on a declared grid, in
  declared hours. Misata also infers grids from column names; this is the
  declared, checkable form, and the inference stays on as a default.
- :class:`~misata.schema.Duplicates` — exactly this many rows are copies of
  another row. Deduplication is the most-written, least-tested logic in any
  pipeline, and it cannot be tested against data with no duplicates in it.

All five use largest-remainder allocation, so a declared 40% is 40% of rows
rather than 40% in expectation. That is the difference between a distribution
and a guarantee, and the guarantee is the product.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterator, List, Optional, Tuple

import numpy as np
import pandas as pd

from misata.exceptions import ConformanceWarning, warn

NS_PER_DAY = 86_400_000_000_000
NS_PER_MINUTE = 60_000_000_000
#: How a missing datetime reads as int64 nanoseconds.
NAT_NS = np.iinfo(np.int64).min


# --------------------------------------------------------------------------- #
# shared helpers
# --------------------------------------------------------------------------- #

def _to_ns(series: pd.Series) -> np.ndarray:
    """Datetimes as int64 nanoseconds, whatever resolution pandas handed us.

    ``Series.astype("int64")`` returns the underlying integers in the column's
    own unit, and that unit is not always nanoseconds: newer pandas builds
    hand back ``datetime64[us]`` from the same input older ones gave as
    ``datetime64[ns]``. Reading those microseconds as nanoseconds is silently
    wrong by a factor of 1000, which put a 2024 timestamp in January 1970 and
    only showed up because CI runs interpreters this machine does not.
    """
    return series.to_numpy(dtype="datetime64[ns]").astype("int64")


def _from_ns(values: np.ndarray) -> pd.Series:
    """The inverse, pinned to nanoseconds so the round trip is exact."""
    return pd.Series(np.asarray(values, dtype="int64").astype("datetime64[ns]"))


def exact_count(n: int, fraction: float) -> int:
    """Rows that must satisfy a declared fraction, rounded half-up.

    Used everywhere in this module so "40%" means a count, not a probability.
    """
    return int(np.floor(n * float(fraction) + 0.5))


def _period_index(ts: pd.Series, unit: str) -> pd.Series:
    """Integer period number, so offsets are simple arithmetic."""
    t = pd.to_datetime(ts, errors="coerce")
    if unit == "day":
        return pd.Series(_to_ns(t) // NS_PER_DAY, index=t.index).astype("Int64")
    if unit == "week":
        return pd.Series(_to_ns(t) // (7 * NS_PER_DAY), index=t.index).astype("Int64")
    return (t.dt.year.astype("Int64") * 12 + t.dt.month.astype("Int64") - 1)


def _period_start_ns(period: int, unit: str) -> Tuple[int, int]:
    """(start_ns, length_ns) for a period index produced by ``_period_index``."""
    if unit == "day":
        return period * NS_PER_DAY, NS_PER_DAY
    if unit == "week":
        return period * 7 * NS_PER_DAY, 7 * NS_PER_DAY
    year, month = divmod(int(period), 12)
    start = pd.Timestamp(year=year, month=month + 1, day=1)
    end = start + pd.offsets.MonthBegin(1)
    return start.value, end.value - start.value


def _period_bounds(periods: np.ndarray, unit: str) -> Tuple[np.ndarray, np.ndarray]:
    """(start_ns, length_ns) for a whole array of period indices at once.

    The scalar :func:`_period_start_ns` built two ``pd.Timestamp`` objects per
    call, which is fine once and ruinous per row: it made ``apply_retention``
    100x slower than every other pass in the module (147k rows/sec against
    2.4M-18M). Months are resolved by casting months-since-epoch straight to
    ``datetime64[M]``, which numpy does exactly and without pandas' deprecation
    churn around ``PeriodIndex`` ordinals.
    """
    p = np.asarray(periods, dtype="int64")
    if unit == "day":
        return p * NS_PER_DAY, np.full(p.shape, NS_PER_DAY, dtype="int64")
    if unit == "week":
        return (p * 7 * NS_PER_DAY,
                np.full(p.shape, 7 * NS_PER_DAY, dtype="int64"))
    # `_period_index` encodes months as year*12 + month - 1, i.e. months since
    # year 0; numpy counts from 1970.
    m = p - 1970 * 12
    starts = m.astype("datetime64[M]").astype("datetime64[ns]").astype("int64")
    nexts = (m + 1).astype("datetime64[M]").astype("datetime64[ns]").astype("int64")
    return starts, nexts - starts


def _condition_mask(df: pd.DataFrame, column: str, op: str, value: Any) -> pd.Series:
    col = df[column]
    if op == "==":
        m = col == value
    elif op == "!=":
        m = col != value
    elif op == "in":
        m = col.isin(value if isinstance(value, (list, tuple, set)) else [value])
    elif op == "not_in":
        m = ~col.isin(value if isinstance(value, (list, tuple, set)) else [value])
    elif op == ">":
        m = col > value
    elif op == ">=":
        m = col >= value
    elif op == "<":
        m = col < value
    else:
        m = col <= value
    return m.fillna(False)


# --------------------------------------------------------------------------- #
# cohort retention
# --------------------------------------------------------------------------- #

def apply_retention(
    tables: Dict[str, pd.DataFrame],
    spec: Any,
    rng: np.random.Generator,
) -> Dict[str, pd.DataFrame]:
    """Rewrite the event table's entity key and timestamp to realise the curve.

    Only those two columns are touched, because those are what a retention
    query reads. Everything else the event carries is left exactly as generated.

    The allocation is deterministic given the seed: entities are ordered within
    their cohort and the first ``n`` are the ones retained at each offset, so a
    customer active at offset 2 is also active at offset 1 whenever the curve
    is non-increasing. That nesting is what real retention looks like, and it
    falls out of using a stable order rather than an independent draw per cell.
    """
    events = tables.get(spec.table)
    cohorts = tables.get(spec.cohort_table)
    if events is None or cohorts is None or events.empty or cohorts.empty:
        return tables
    for name, df, col in ((spec.cohort_table, cohorts, spec.cohort_key),
                          (spec.cohort_table, cohorts, spec.cohort_time),
                          (spec.table, events, spec.cohort_key),
                          (spec.table, events, spec.event_time)):
        if col not in df.columns:
            warn(
                f"CohortRetention on '{spec.table}': column '{col}' missing from "
                f"'{name}'. Skipping.",
                ConformanceWarning,
            )
            return tables

    c = cohorts[[spec.cohort_key, spec.cohort_time]].dropna().copy()
    c["_p"] = _period_index(c[spec.cohort_time], spec.unit)
    c = c.dropna(subset=["_p"])
    if c.empty:
        return tables

    # (entity, period) cells that must contain at least one event.
    parts_entity: List[np.ndarray] = []
    parts_period: List[np.ndarray] = []
    offsets = sorted(spec.curve)
    for cohort_period, grp in c.groupby("_p", sort=True):
        members = grp[spec.cohort_key].to_numpy()
        # Stable order, shuffled once per cohort so membership is not tied to
        # insertion order, then reused across offsets to give nested retention.
        members = members[rng.permutation(len(members))]
        size = len(members)
        for offset in offsets:
            keep = exact_count(size, spec.curve[offset])
            if keep <= 0:
                continue
            parts_entity.append(members[:keep])
            parts_period.append(np.full(
                keep, int(cohort_period) + int(offset), dtype="int64"))

    if not parts_entity:
        return tables
    cell_entity = np.concatenate(parts_entity)
    cell_period = np.concatenate(parts_period)
    if len(cell_entity) > len(events):
        warn(
            f"CohortRetention on '{spec.table}': the curve needs "
            f"{len(cell_entity)} active entity-periods but the table has only "
            f"{len(events)} rows. Raise {spec.table}.row_count to at least "
            f"{len(cell_entity)}; the curve cannot be honoured as declared.",
            ConformanceWarning,
        )
        return tables

    ev = events.copy()
    n = len(ev)
    # One row per required cell first, then spread the surplus over the cells so
    # busy entities look busy rather than every entity having exactly one event.
    surplus = n - len(cell_entity)
    if surplus > 0:
        idx = rng.integers(0, len(cell_entity), size=surplus)
        cell_entity = np.concatenate([cell_entity, cell_entity[idx]])
        cell_period = np.concatenate([cell_period, cell_period[idx]])

    order = rng.permutation(n)
    # The key keeps the cohort table's own dtype. Building it as an object array
    # turned an int64 foreign key into object, which survives a groupby and
    # then breaks the first join someone writes against it.
    keys = np.empty(n, dtype=cell_entity.dtype)
    keys[order] = cell_entity
    periods = np.empty(n, dtype="int64")
    periods[order] = cell_period

    starts, lengths = _period_bounds(periods, spec.unit)
    within = (rng.random(n) * np.maximum(lengths, 1)).astype("int64")
    stamps = starts + np.minimum(within, np.maximum(lengths - 1, 0))

    ev[spec.cohort_key] = keys
    ev[spec.event_time] = stamps.astype("datetime64[ns]")
    tables[spec.table] = ev
    return tables


# --------------------------------------------------------------------------- #
# missingness (MNAR)
# --------------------------------------------------------------------------- #

def apply_missingness(
    tables: Dict[str, pd.DataFrame],
    spec: Any,
    rng: np.random.Generator,
) -> Dict[str, pd.DataFrame]:
    """Null exactly the declared fraction of matching and non-matching rows."""
    df = tables.get(spec.table)
    if df is None or df.empty or spec.column not in df.columns:
        if df is not None and spec.column not in df.columns:
            warn(
                f"Missingness on '{spec.table}': column '{spec.column}' not "
                f"found. Skipping.",
                ConformanceWarning,
            )
        return tables

    df = df.copy()
    if spec.when_column and spec.when_column in df.columns:
        match = _condition_mask(df, spec.when_column, spec.when_op, spec.when_value)
    elif spec.when_column:
        warn(
            f"Missingness on '{spec.table}.{spec.column}': condition column "
            f"'{spec.when_column}' not found; applying the rate to every row.",
            ConformanceWarning,
        )
        match = pd.Series(True, index=df.index)
    else:
        match = pd.Series(True, index=df.index)

    # An integer column cannot hold NaN, so widen before nulling rather than
    # silently coercing values.
    if pd.api.types.is_integer_dtype(df[spec.column]):
        df[spec.column] = df[spec.column].astype("float64")

    for mask, rate in ((match, spec.rate), (~match, spec.else_rate)):
        pool = df.index[mask]
        k = exact_count(len(pool), rate)
        if k <= 0 or len(pool) == 0:
            continue
        chosen = rng.choice(np.asarray(pool), size=min(k, len(pool)), replace=False)
        if pd.api.types.is_datetime64_any_dtype(df[spec.column]):
            df.loc[chosen, spec.column] = pd.NaT
        else:
            df.loc[chosen, spec.column] = np.nan

    tables[spec.table] = df
    return tables


# --------------------------------------------------------------------------- #
# late / out-of-order arrival
# --------------------------------------------------------------------------- #

def apply_late_arrival(
    tables: Dict[str, pd.DataFrame],
    spec: Any,
    rng: np.random.Generator,
) -> Dict[str, pd.DataFrame]:
    """Write an ingest timestamp where exactly ``late_fraction`` arrive late.

    "Late" means at least a full day after the event, which is the threshold
    that actually matters: it is the case where the row lands in a later daily
    partition than the one it belongs to, and therefore the case an incremental
    model can miss.
    """
    df = tables.get(spec.table)
    if df is None or df.empty:
        return tables
    if spec.event_time not in df.columns:
        warn(
            f"LateArrival on '{spec.table}': event column '{spec.event_time}' "
            f"not found. Skipping.",
            ConformanceWarning,
        )
        return tables
    if spec.ingest_time not in df.columns:
        warn(
            f"LateArrival on '{spec.table}': ingest column '{spec.ingest_time}' "
            f"is not declared on the table, so there is nowhere to record the "
            f"delay. Add it as a nullable datetime column.",
            ConformanceWarning,
        )
        return tables

    df = df.copy()
    event = pd.to_datetime(df[spec.event_time], errors="coerce")
    if event.isna().all():
        return tables
    base = _to_ns(event.fillna(event.min()))

    n = len(df)
    k = exact_count(n, spec.late_fraction)
    late_rows = rng.choice(n, size=min(k, n), replace=False) if k > 0 else np.array([], dtype=int)
    is_late = np.zeros(n, dtype=bool)
    is_late[late_rows] = True

    delay = np.empty(n, dtype="int64")
    # Punctual rows: minutes, never zero, so ingest is still distinguishable
    # from the event instant. Critically, the delay is also clipped so ingest
    # stays inside the event's own calendar day. "Late" has to mean "landed in
    # a later partition", because that is the case an incremental model can
    # miss; a row ingested 90 minutes after an 23:30 event is not late in any
    # sense a warehouse cares about, but a naive 24-hour rule would still count
    # the day boundary it crossed.
    on_time_cap = max(int(spec.on_time_max_minutes), 1) * NS_PER_MINUTE
    punctual = ~is_late
    if punctual.any():
        drawn = rng.integers(1, on_time_cap, size=int(punctual.sum()))
        until_midnight = (NS_PER_DAY - (base[punctual] % NS_PER_DAY)) - 1
        delay[punctual] = np.minimum(drawn, np.maximum(until_midnight, 1))
    # Late rows: at least one full day, up to the declared bound.
    if is_late.any():
        lo, hi = NS_PER_DAY, max(int(spec.max_delay_days), 1) * NS_PER_DAY
        delay[is_late] = rng.integers(lo, max(hi, lo + 1), size=int(is_late.sum()))

    df[spec.ingest_time] = pd.to_datetime(base + delay)
    tables[spec.table] = df
    return tables


# --------------------------------------------------------------------------- #
# time grids
# --------------------------------------------------------------------------- #

def apply_time_grid(
    tables: Dict[str, pd.DataFrame],
    spec: Any,
    rng: np.random.Generator,
    config: Any = None,
) -> Dict[str, pd.DataFrame]:
    """Move each timestamp to the next slot on its declared grid.

    Forward-only, and that is the whole design. The first version folded values
    into the hour window by remainder, which is prettier and wrong: it moved
    23:50 back to 16:50 and 86 support tickets ended up opened before their
    customer had signed up. Causality is enforced earlier in the run, so a pass
    that lowers a timestamp afterwards can silently undo it, and every causal
    guarantee in Misata is a lower bound.

    Moving only forward cannot break a lower bound anywhere in the schema, by
    construction rather than by luck. What it can do is push a value past a
    same-day upper bound, and ``coherence_audit`` reports that rather than
    hiding it. A value whose next slot is past the last slot of the day moves
    to the first slot of the next day, so the date can advance by one.

    With ``config``, the columns declared ``after_column`` this one move with
    it and keep their declared gaps: a ``date`` follower moves by the
    calendar days its base's day moved. The column's own base stays put.
    A column that itself follows a base keeps its own gap: a value the next
    slot would carry past ``max_delta_days`` takes the latest slot inside
    the gap instead, which feasibility guarantees exists
    (``time_grid_outside_gap``).
    """
    df = tables.get(spec.table)
    if df is None or df.empty or spec.column not in df.columns:
        return tables
    col = pd.to_datetime(df[spec.column], errors="coerce")
    known = col.notna().values
    if not known.any():
        return tables

    grid = int(spec.minute_grid)
    lo, hi = (spec.hours if spec.hours else (0, 24))
    first = -(-(lo * 60) // grid) * grid          # first slot at or after open
    last = ((hi * 60 - 1) // grid) * grid          # last slot strictly inside
    if first > last:
        warn(
            f"TimeGrid on '{spec.table}.{spec.column}': a {grid}-minute grid "
            f"has no slot inside {lo:02d}:00-{hi:02d}:00. Use a finer grid or "
            f"a wider window; the column is left as generated.",
            ConformanceWarning,)
        return tables

    ns = _to_ns(col)
    day = np.where(known, ns // NS_PER_DAY, 0)
    # Ceil in nanoseconds, not minutes. Rounding the minute up and then zeroing
    # the seconds looks forward-only and is not: 16:30:56 became 16:30:00 and
    # four tickets slid back behind their customer's signup. The ceiling has to
    # happen at the resolution the value is actually carrying.
    within = np.where(known, ns - day * NS_PER_DAY, 0)
    grid_ns = grid * NS_PER_MINUTE
    slot = (-(-within // grid_ns) * grid_ns) // NS_PER_MINUTE
    slot = np.maximum(slot, first)
    rolled = slot > last                           # nothing left today
    slot = np.where(rolled, first, slot)
    day = day + rolled.astype("int64")

    if spec.seconds == "zero":
        sub = np.zeros(len(slot), dtype="int64")
    else:
        sub = rng.integers(0, 60, size=len(slot)) * (NS_PER_MINUTE // 60)

    out = df.copy()
    new_ns = np.where(known, day * NS_PER_DAY + slot * NS_PER_MINUTE + sub, 0)
    gap = _gap_window(out, config, spec.table, spec.column) if config is not None else None
    if gap is not None:
        new_ns = _held_in_gap(new_ns, known, gap, grid, first, last)
    stamped = _from_ns(new_ns)
    stamped[~known] = pd.NaT
    new_ns = _to_ns(stamped)

    # Carry the row's later timestamps along. A ticket created at 16:52 and
    # resolved at 16:58 must not come out created at 17:00 and resolved at
    # 16:58: moving one column of a row forward past another one silently
    # inverts the row. The column's declared followers keep their gaps, and
    # any other column that sat at or after this one, up to where it lands,
    # keeps the exact gap it had. A column the move lands exactly on is
    # carried too: 09:09 -> 09:15 beside a departure at 09:15 would otherwise
    # turn "left after arriving" into a zero-length stay.
    rows = np.flatnonzero(known & (new_ns != ns))
    if rows.size:
        from misata.intervals import _carry_followers, _carry_later

        followers = (_carry_followers(out, config, spec.table, spec.column, rows,
                                      new_ns[rows] - ns[rows], upstream=False)
                     if config is not None else set())
        _carry_later(out, spec.column, rows, ns[rows], new_ns[rows], followers)

    out[spec.column] = stamped.values
    tables[spec.table] = out
    return tables


def _gap_window(df: pd.DataFrame, config: Any, table: str,
                column: str) -> Optional[Tuple[np.ndarray, np.ndarray]]:
    """The earliest and latest instant, in ns, each row's ``after_column`` gap allows ``column``.

    None when ``column`` follows no base in ``df`` as a datetime.
    """
    declared = {c.name: c for c in (getattr(config, "columns", None) or {}).get(table, [])}
    spec = declared.get(column)
    params = (spec.distribution_params or {}) if spec is not None else {}
    base = params.get("after_column")
    if spec is None or spec.type != "datetime" or base not in df.columns:
        return None
    base_ns = _to_ns(pd.to_datetime(df[base], errors="coerce"))
    missing = base_ns == NAT_NS
    low = int(float(params.get("min_delta_days", 1)) * NS_PER_DAY)
    high = int(float(params.get("max_delta_days", 30)) * NS_PER_DAY)
    return (np.where(missing, NAT_NS, base_ns + np.where(missing, 0, low)),
            np.where(missing, NAT_NS, base_ns + np.where(missing, 0, high)))


def _held_in_gap(stamped: np.ndarray, known: np.ndarray, gap: Tuple[np.ndarray, np.ndarray],
                 grid: int, first: int, last: int) -> np.ndarray:
    """``stamped`` with each slot past its gap's end moved to the latest slot inside it.

    ``first`` and ``last`` are the day's first and last slot in minutes. A
    value whose base is missing keeps its slot.
    """
    lower, upper = gap
    over = known & (lower != NAT_NS) & (stamped > upper)
    if not over.any():
        return stamped
    limit = upper[over]
    day = limit // NS_PER_DAY
    minute = ((limit - day * NS_PER_DAY) // NS_PER_MINUTE) // grid * grid
    minute = np.minimum(minute, last)
    early = minute < first
    day = day - early.astype("int64")
    minute = np.where(early, last, minute)
    slot = day * NS_PER_DAY + minute * NS_PER_MINUTE
    sub = np.minimum(stamped[over] % NS_PER_MINUTE, limit - slot)
    out = stamped.copy()
    out[over] = slot + sub
    return out


# --------------------------------------------------------------------------- #
# duplicates
# --------------------------------------------------------------------------- #

def identity_columns(config: Any, table: str, df: pd.DataFrame) -> List[str]:
    """Columns that must survive a duplication: the primary key, and anything
    another table points at.

    A duplicate record in the real world is the same entity entered twice under
    different surrogate keys, which is exactly what a deduplication step is
    asked to find. Copying the key as well makes it a different thing: the
    donor's key now appears twice and the recipient's key does not appear at
    all, so every child row that referenced it is orphaned. Measured on a
    3,000-row customers table with 30 declared duplicates: 2,970 distinct ids
    and 211 orphaned orders, against a stated guarantee of zero.
    """
    protected: List[str] = []
    for column in (getattr(config, "columns", None) or {}).get(table, []):
        if getattr(column, "primary_key", False) or getattr(column, "unique", False):
            protected.append(column.name)
    for rel in (getattr(config, "relationships", None) or []):
        if rel.parent_table == table:
            protected.append(rel.parent_key)
    if "id" in df.columns and "id" not in protected:
        protected.append("id")
    return [c for c in dict.fromkeys(protected) if c in df.columns]


def _rollup_columns(config: Any) -> Iterator[Tuple[str, str, str]]:
    """``(table, column, declaration)`` for each column a roll-up writes, sums, joins or filters on."""
    from misata.rollups import effective_rollups

    relationships = getattr(config, "relationships", None) or []
    for spec in effective_rollups(config):
        name = f"roll-up {spec.parent_table}.{spec.target_column}"
        yield spec.parent_table, spec.target_column, name
        leaf = [spec.column, *(spec.where or {})]
        yield from ((spec.from_table, column, name) for column in leaf if column)
        hops = [spec.from_table, *(spec.via or [])]
        for child, parent in zip(hops, hops[1:], strict=False):
            rel = next((r for r in relationships
                        if r.parent_table == parent and r.child_table == child), None)
            if rel is not None:
                yield child, rel.child_key, name
        yield hops[-1], spec.fk, name


def _curve_columns(config: Any) -> Iterator[Tuple[str, str, str]]:
    """Columns an outcome curve, rate curve or exact incidence counts per period or group."""
    for curve in getattr(config, "outcome_curves", None) or []:
        name = f"outcome curve on {curve.table}.{curve.column}"
        if curve.value_mode != "count":
            yield curve.table, curve.column, name
        yield curve.table, curve.time_column, name
    for rate in getattr(config, "rate_curves", None) or []:
        for column in (rate.column, rate.time_column):
            yield rate.table, column, f"rate curve on {rate.table}.{rate.column}"
    for table, columns in (getattr(config, "columns", None) or {}).items():
        for column in columns or []:
            spec = (column.distribution_params or {}).get("exact_incidence")
            if isinstance(spec, dict) and spec.get("mode") == "exact":
                name = f"exact_incidence on {table}.{column.name}"
                yield table, column.name, name
                if spec.get("group_by"):
                    yield table, spec["group_by"], name


def _ledger_columns(config: Any) -> Iterator[Tuple[str, str, str]]:
    """Columns group shares, waterfalls, stock flows and child-count bounds total."""
    from misata.stockflow import read_columns, written_columns

    for share in getattr(config, "group_shares", None) or []:
        for column in (share.measure, share.group_column):
            yield share.table, column, f"group shares on {share.table}.{share.measure}"
    for fall in getattr(config, "waterfalls", None) or []:
        for column in (fall.period_column, fall.type_column, fall.amount_column,
                       fall.segment_column):
            if column:
                yield fall.table, column, f"waterfall on {fall.table}"
    for flow in getattr(config, "stock_flows", None) or []:
        for table, column, _ in read_columns(flow) + written_columns(flow):
            yield table, column, f"stock flow {flow.table}"
    for rel in getattr(config, "relationships", None) or []:
        if rel.min_children or rel.max_children is not None:
            yield (rel.child_table, rel.child_key,
                   f"children per parent {rel.parent_table}->{rel.child_table}")


def aggregate_columns(config: Any) -> Dict[Tuple[str, str], str]:
    """Columns an exact aggregate declaration totals, each with the first declaration that does.

    Curves and rates sum or count a column per period, group shares a
    measure per group, roll-ups a child column per parent, ledgers and
    waterfalls their postings, and child-count bounds the rows per parent.
    A duplicated record keeps these as generated, as it keeps its keys:
    copying one row's value or period over another's would move every total
    they feed.
    """
    out: Dict[Tuple[str, str], str] = {}
    for source in (_curve_columns, _rollup_columns, _ledger_columns):
        for table, column, declaration in source(config):
            out.setdefault((table, column), declaration)
    return out


def _row_couplings(config: Any, table: str) -> List[set]:
    """Groups of ``table``'s columns a row-level declaration ties together.

    A constraint's columns, a time and the base it follows, a formula and
    the columns it reads, a ``null_if`` and its trigger, and a foreign key
    with what its parent constrains: the child time, the partition columns,
    the times ``relative_to`` that parent and the parent attributes the row
    carries (named for the parent, or one it owns, as the generator copies
    them across the key).
    """
    from misata.formulas import formula_references
    from misata.simulator._helpers import _PARENT_OWNED_ATTRS

    columns = (getattr(config, "columns", None) or {}).get(table, [])
    names = {c.name for c in columns}
    groups: List[set] = []
    for spec in getattr(config, "tables", None) or []:
        if spec.name == table:
            groups += [{getattr(rule, k, None) for k in ("column", "column_a", "column_b",
                                                         "low_column", "high_column",
                                                         "when_column", "then_column")}
                       for rule in getattr(spec, "constraints", None) or []]
    for column in columns:
        params = column.distribution_params or {}
        reads = formula_references(str(params["formula"]))[0] if params.get("formula") else set()
        trigger = (params.get("null_if") or {}).get("column") if isinstance(
            params.get("null_if"), dict) else None
        groups.append({column.name, params.get("after_column"), params.get("depends_on"),
                       trigger, *reads})
    for rel in getattr(config, "relationships", None) or []:
        if rel.child_table != table:
            continue
        parent = {c.name for c in (getattr(config, "columns", None) or {}).get(rel.parent_table, [])}
        head = rel.parent_table.lower().rstrip("s") + "_"
        carried = {name for name in names & parent if not name.lower().endswith("_id")
                   and (name.lower().startswith(head) or name.lower() in _PARENT_OWNED_ATTRS)}
        linked = {c.name for c in columns
                  if str((c.distribution_params or {}).get("relative_to", "")).startswith(
                      rel.parent_table + ".")}
        groups.append({rel.child_key, *rel.partition_by, *linked, *carried,
                       rel.child_time if not rel.child_time_table else None})
    return [group & names for group in groups]


def _read_by_other_rows(config: Any, table: str) -> set:
    """Columns of ``table`` that rows of other tables were generated against.

    As a parent: the start and end temporal eligibility holds a child
    inside, the ``partition_by`` columns a child shares, the attributes a
    child carries across the key, and the columns a child's time is
    ``relative_to`` or a formula reads as ``@table.column``. As the owner of
    a relationship's ``child_time``: that time. A duplicated row that took
    another row's value here would move what those rows already depend on.
    """
    from misata.formulas import formula_references
    from misata.simulator._helpers import _PARENT_OWNED_ATTRS

    all_columns = getattr(config, "columns", None) or {}
    own = {c.name for c in all_columns.get(table, [])}
    read: set = set()
    head = table.lower().rstrip("s") + "_"
    for rel in getattr(config, "relationships", None) or []:
        if rel.child_time and rel.child_time_table == table:
            read.add(rel.child_time)
        if rel.parent_table != table:
            continue
        read |= {rel.parent_time, rel.parent_end, *(rel.partition_by or [])}
        read |= {c.name for c in all_columns.get(rel.child_table, [])
                 if c.name in own and not c.name.lower().endswith("_id")
                 and (c.name.lower().startswith(head) or c.name.lower() in _PARENT_OWNED_ATTRS)}
    for name, columns in all_columns.items():
        for column in columns:
            params = column.distribution_params or {}
            target = str(params.get("relative_to") or "")
            if target.startswith(table + "."):
                read.add(target.split(".", 1)[1])
            if name != table and params.get("formula"):
                read |= {col for ref, col in formula_references(str(params["formula"]))[1]
                         if ref == table}
    return read & own


def row_rule_columns(config: Any, table: str) -> set:
    """Columns of ``table`` whose value a row-level declaration relates to another value.

    A formula column and every column a formula reads, the columns of each
    constraint and of each time that follows another, and a column a
    cross-table constraint on another table compares against. Moving one of
    these on its own could break the rule that ties it.
    """
    out: set = set()
    for group in _row_couplings(config, table):
        if len(group) > 1:
            out |= group
    for column in (getattr(config, "columns", None) or {}).get(table, []):
        if (column.distribution_params or {}).get("formula"):
            out.add(column.name)
    for spec in getattr(config, "tables", None) or []:
        for rule in getattr(spec, "constraints", None) or []:
            if spec.name == table:
                out |= {getattr(rule, k, None) for k in ("column", "column_a", "column_b")}
            elif getattr(rule, "parent_table", None) == table:
                out.add(getattr(rule, "parent_column", None))
    out.discard(None)
    return out


def held_columns(config: Any, table: str) -> set:
    """Columns of ``table`` a duplicated record keeps as generated, besides its keys.

    Every column an exact aggregate totals (:func:`aggregate_columns`), every
    column rows of other tables were generated against
    (:func:`_read_by_other_rows`), and every column a row-level declaration
    ties to one of those, so a copy never splits a row rule between a kept
    value and a copied one.
    """
    held = {column for (name, column) in aggregate_columns(config) if name == table}
    held |= _read_by_other_rows(config, table)
    groups = _row_couplings(config, table)
    grew = bool(held)
    while grew:
        grew = False
        for group in groups:
            if group & held and not group <= held:
                held |= group
                grew = True
    return held


def apply_duplicates(
    tables: Dict[str, pd.DataFrame],
    spec: Any,
    rng: np.random.Generator,
    config: Any = None,
) -> Dict[str, pd.DataFrame]:
    """Make exactly the declared number of rows duplicates of another row.

    Rows are overwritten, never appended, so the declared ``row_count`` still
    holds and ``keys`` stay unique. Only rows whose ``subset`` value is
    currently unique are eligible as donor or recipient, which is what makes
    the final excess exact rather than approximate: each copy raises
    ``len(df) - len(df[subset].drop_duplicates())`` by exactly one.

    Without an explicit ``subset``, identity columns, the columns an exact
    aggregate totals and the columns other tables' rows were generated
    against, with those a row rule ties to them (:func:`held_columns`), are
    kept as generated and left out of the comparison, like ``keys``: a copy
    is the same record under a fresh key, and every declared total, row rule
    and child placement still holds. A ``subset`` naming
    an aggregate column is refused by feasibility.
    """
    df = tables.get(spec.table)
    if df is None or df.empty:
        return tables

    keys = [k for k in (spec.keys or []) if k in df.columns]
    if config is not None and not spec.subset:
        # An explicit subset is the caller saying exactly which columns to copy,
        # and that is their call to make. Only the default is changed.
        held = sorted(held_columns(config, spec.table))
        keys = list(dict.fromkeys(keys + identity_columns(config, spec.table, df) + held))
    subset = [c for c in (spec.subset or [c for c in df.columns if c not in keys])
              if c in df.columns]
    if not subset:
        warn(
            f"Duplicates on '{spec.table}': no comparable columns left after "
            f"excluding keys {keys}. Skipping.",
            ConformanceWarning,)
        return tables

    n = int(spec.count) if spec.count is not None else exact_count(len(df), spec.fraction)
    if n <= 0:
        return tables

    # `duplicated` is one hash pass. `len(df) - len(df[subset].drop_duplicates())`
    # is the same number but materialises a deduplicated copy of every column,
    # and the groupby-transform this replaced was the slowest thing in the
    # module at scale.
    existing = int(df.duplicated(subset=subset).sum())
    if existing > n:
        warn(
            f"Duplicates on '{spec.table}': the table already contains "
            f"{existing} duplicate row(s) on {subset}, more than the {n} "
            f"declared. The subset is not distinct enough to control; add a "
            f"high-cardinality column to 'subset' or raise 'count'.",
            ConformanceWarning,)
        return tables
    need = n - existing
    if need == 0:
        return tables

    # Rows currently alone on `subset`: not a member of any duplicated group.
    in_dup_group = df.duplicated(subset=subset, keep=False).to_numpy()
    unique_pos = np.flatnonzero(~in_dup_group)
    if len(unique_pos) < 2 * need:
        warn(
            f"Duplicates on '{spec.table}': {need} more duplicate(s) declared "
            f"but only {len(unique_pos)} row(s) are currently unique on "
            f"{subset}, so at most {len(unique_pos) // 2} can be made. Lower "
            f"'count', or widen 'subset'.",
            ConformanceWarning,)
        need = len(unique_pos) // 2
        if need == 0:
            return tables

    tables[spec.table] = copy_rows(df, subset, unique_pos, need, rng)[0]
    return tables


def copy_rows(df: pd.DataFrame, subset: List[str], eligible: np.ndarray, need: int,
              rng: np.random.Generator) -> Tuple[pd.DataFrame, np.ndarray]:
    """``df`` with ``need`` rows overwritten on ``subset`` by copies of others.

    Donors and recipients are drawn, without overlap, from the positions in
    ``eligible``. Returns the new frame and the recipients' positions.
    """
    picked = rng.permutation(eligible)[: 2 * need]
    donors, recipients = picked[:need], picked[need:]
    out = df.copy()
    # Column by column, in each column's own dtype. Lifting the block into a
    # single 2-D array would coerce every column to object and silently widen
    # the integer columns on the way back in.
    for col in subset:
        vals = out[col].to_numpy(copy=True)
        vals[recipients] = vals[donors]
        out[col] = vals
    return out, recipients


# --------------------------------------------------------------------------- #
# outliers and typos: dirt with an answer key
# --------------------------------------------------------------------------- #

def robust_scale(values: np.ndarray) -> Tuple[float, float]:
    """(median, robust sigma) via MAD, scaled so it matches std for normal data.

    Used by both the generator and the audit, so they cannot disagree about what
    "six sigma out" means. Mean and standard deviation would be wrong here: the
    outliers being placed inflate the very scale they are measured against, so
    the threshold would drift as the count rose.
    """
    v = np.asarray(values, dtype=float)
    v = v[np.isfinite(v)]
    if v.size == 0:
        return 0.0, 1.0
    med = float(np.median(v))
    mad = float(np.median(np.abs(v - med)))
    return med, (mad * 1.4826) or (float(np.std(v)) or 1.0)


def apply_outliers(
    tables: Dict[str, pd.DataFrame],
    spec: Any,
    rng: np.random.Generator,
) -> Dict[str, pd.DataFrame]:
    """Push exactly the declared number of rows past the declared distance."""
    df = tables.get(spec.table)
    if df is None or df.empty or spec.column not in df.columns:
        return tables
    col = pd.to_numeric(df[spec.column], errors="coerce")
    if col.notna().sum() < 4:
        warn(
            f"Outliers on '{spec.table}.{spec.column}': needs at least 4 numeric "
            f"values to have a scale at all. Skipping.",
            ConformanceWarning,)
        return tables

    n = int(spec.count) if spec.count is not None else exact_count(len(df), spec.fraction)
    if n <= 0:
        return tables

    med, sigma = robust_scale(col.to_numpy())
    already = np.flatnonzero(
        (np.abs(col.to_numpy(dtype=float) - med) / sigma >= spec.sigma))
    eligible = np.flatnonzero(col.notna().to_numpy())
    eligible = np.setdiff1d(eligible, already, assume_unique=False)
    if n < len(already):
        warn(
            f"Outliers on '{spec.table}.{spec.column}': the column already holds "
            f"{len(already)} value(s) beyond {spec.sigma:g} robust sigma, more "
            f"than the {n} declared. Raise 'count', or raise 'sigma' so the "
            f"declaration is about values you actually placed.",
            ConformanceWarning,)
        return tables
    need = n - len(already)
    if need > len(eligible):
        warn(
            f"Outliers on '{spec.table}.{spec.column}': {need} more outlier(s) "
            f"declared but only {len(eligible)} row(s) are available. Lower "
            f"'count'.",
            ConformanceWarning,)
        need = len(eligible)
    if need <= 0:
        return tables

    picked = rng.permutation(eligible)[:need]
    # Comfortably past the line, so a later rounding pass cannot pull one back
    # under it and turn an exact count into an off-by-a-few.
    dist = (spec.sigma + 1.0 + rng.random(need) * 3.0) * sigma
    if spec.direction == "high":
        sign = np.ones(need)
    elif spec.direction == "low":
        sign = -np.ones(need)
    else:
        sign = rng.choice([-1.0, 1.0], size=need)

    out = df.copy()
    # copy=True matters: to_numpy can hand back a read-only view of the block,
    # and the write then raises inside the generic handler, so the pass appears
    # to do nothing while reporting success.
    vals = pd.to_numeric(out[spec.column],
                         errors="coerce").to_numpy(dtype=float, copy=True)
    vals[picked] = med + sign * dist
    out[spec.column] = vals
    tables[spec.table] = out
    return tables


def _corrupt(text: str, rng: np.random.Generator) -> str:
    """One plausible keyboard slip: transpose, double, or drop a character."""
    if len(text) < 2:
        return text + text[-1:]
    kind = int(rng.integers(0, 3))
    i = int(rng.integers(0, len(text) - 1))
    if kind == 0:                                   # transpose
        return text[:i] + text[i + 1] + text[i] + text[i + 2:]
    if kind == 1:                                   # double a character
        return text[:i] + text[i] + text[i:]
    return text[:i] + text[i + 1:]                  # drop a character


def apply_typos(
    tables: Dict[str, pd.DataFrame],
    spec: Any,
    config: Any,
    rng: np.random.Generator,
) -> Dict[str, pd.DataFrame]:
    """Corrupt exactly the declared number of values away from the vocabulary."""
    df = tables.get(spec.table)
    if df is None or df.empty or spec.column not in df.columns:
        return tables

    choices, pattern = _typo_vocabulary(config, spec.table, spec.column)
    if choices is None and pattern is None:
        warn(
            f"Typos on '{spec.table}.{spec.column}': the column declares "
            f"neither 'choices' nor 'pattern', so a typo in it is "
            f"unfalsifiable and the audit could not check the count. Declare "
            f"one of them, or drop this typos entry.",
            ConformanceWarning,)
        return tables

    n = int(spec.count) if spec.count is not None else exact_count(len(df), spec.fraction)
    if n <= 0:
        return tables

    as_str = df[spec.column].astype("string")
    ok = _typo_clean_mask(as_str, choices, pattern)
    clean = np.flatnonzero(ok.to_numpy())
    dirty_now = int(len(df) - len(clean) - int(as_str.isna().sum()))
    if dirty_now > n:
        warn(
            f"Typos on '{spec.table}.{spec.column}': {dirty_now} value(s) are "
            f"already outside the declared choices, more than the {n} asked "
            f"for. Raise 'count'.",
            ConformanceWarning,)
        return tables
    need = n - dirty_now
    if need > len(clean):
        warn(
            f"Typos on '{spec.table}.{spec.column}': {need} typo(s) declared but "
            f"only {len(clean)} clean value(s) exist. Lower 'count'.",
            ConformanceWarning,)
        need = len(clean)
    if need <= 0:
        return tables

    picked = rng.permutation(clean)[:need]
    values = df[spec.column].astype(object).to_numpy().copy()
    for i in picked:
        original = str(values[i])
        for _ in range(8):                       # a slip that lands back on a
            candidate = _corrupt(original, rng)  # legal value is not a typo
            if candidate != original and not _typo_is_clean(
                    candidate, choices, pattern):
                values[i] = candidate
                break
        else:
            # Guaranteed illegal for both vocabularies: '?' is outside every
            # declared choice set, and outside any pattern that did not ask
            # for it.
            values[i] = original + "?"
    out = df.copy()
    out[spec.column] = values
    tables[spec.table] = out
    return tables


def _typo_vocabulary(config: Any, table: str, column: str):
    """(choices, compiled pattern) for a column, whichever it declares.

    A typo is only a guarantee if something can say what a legal value looks
    like. `choices` enumerates them; `pattern` describes them, and Misata's
    pattern syntax is regex-shaped already, so it doubles as the checker. A
    free-text column has neither, and a typo in it is unfalsifiable.
    """
    for c in (config.columns.get(table, []) or []):
        if c.name != column:
            continue
        p = c.distribution_params or {}
        raw = p.get("choices")
        if raw:
            return {str(x) for x in raw}, None
        pat = p.get("pattern")
        if isinstance(pat, (list, tuple)):
            pat = [str(x) for x in pat if str(x)]
            if not pat:
                return None, None
            joined = "|".join(f"(?:{x})" for x in pat)
        elif pat:
            joined = str(pat)
        else:
            return None, None
        try:
            return None, re.compile(joined)
        except re.error:
            return None, None
    return None, None


def _typo_is_clean(value: Any, choices, pattern) -> bool:
    if value is None:
        return True
    text = str(value)
    if choices is not None:
        return text in choices
    if pattern is not None:
        return pattern.fullmatch(text) is not None
    return True


def _typo_clean_mask(as_str: pd.Series, choices, pattern) -> pd.Series:
    if choices is not None:
        return as_str.isin(choices).fillna(False)
    return as_str.map(
        lambda v: pattern.fullmatch(str(v)) is not None
        if v is not None and v is not pd.NA else False).fillna(False)


# --------------------------------------------------------------------------- #
# entry point
# --------------------------------------------------------------------------- #

def apply_dynamics(
    tables: Dict[str, pd.DataFrame],
    config: Any,
    rng: np.random.Generator,
) -> Dict[str, pd.DataFrame]:
    """Apply every declared retention curve, missingness rule, and late arrival.

    Order matters and is deliberate: retention rewrites entity keys and event
    timestamps, so it runs before late arrival (which reads the event
    timestamp) and before missingness (which must be the last word on which
    values are null, or a later pass would fill them back in). Interval
    guarantees (no_overlap, capacity, containment) run on the gridded clocks
    and before any value is nulled.
    """
    for spec in (getattr(config, "retention", None) or []):
        try:
            apply_retention(tables, spec, rng)
        except Exception as e:  # noqa: BLE001 - a failed pass warns and leaves the table as generated
            warn(f"CohortRetention on '{spec.table}' failed ({e}); "
                          f"table left as generated.",
            ConformanceWarning,)
    for spec in (getattr(config, "late_arrivals", None) or []):
        try:
            apply_late_arrival(tables, spec, rng)
        except Exception as e:  # noqa: BLE001 - a failed pass warns and leaves the table as generated
            warn(f"LateArrival on '{spec.table}' failed ({e}); "
                          f"table left as generated.",
            ConformanceWarning,)
    for spec in (getattr(config, "time_grids", None) or []):
        try:
            apply_time_grid(tables, spec, rng, config)
        except Exception as e:  # noqa: BLE001 - a failed pass warns and leaves the column as generated
            warn(f"TimeGrid on '{spec.table}.{spec.column}' failed "
                          f"({e}); column left as generated.",
            ConformanceWarning,)
    # Intervals read the final clocks: a grid moves values forward, and a
    # parent moved past its child is exactly what containment repairs.
    from misata.intervals import apply_intervals
    apply_intervals(tables, config, rng)
    for spec in (getattr(config, "missingness", None) or []):
        try:
            apply_missingness(tables, spec, rng)
        except Exception as e:  # noqa: BLE001 - a failed pass warns and leaves the table as generated
            warn(f"Missingness on '{spec.table}.{spec.column}' failed "
                          f"({e}); table left as generated.",
            ConformanceWarning,)
    for spec in (getattr(config, "outliers", None) or []):
        try:
            apply_outliers(tables, spec, rng)
        except Exception as e:  # noqa: BLE001 - a failed pass warns and leaves the column as generated
            warn(f"Outliers on '{spec.table}.{spec.column}' failed "
                          f"({e}); column left as generated.",
            ConformanceWarning,)
    for spec in (getattr(config, "typos", None) or []):
        try:
            apply_typos(tables, spec, config, rng)
        except Exception as e:  # noqa: BLE001 - a failed pass warns and leaves the column as generated
            warn(f"Typos on '{spec.table}.{spec.column}' failed "
                          f"({e}); column left as generated.",
            ConformanceWarning,)

    # Duplicates are last on purpose. A copy made before missingness ran would
    # have its nulls redrawn independently and stop being a copy.
    for spec in (getattr(config, "duplicates", None) or []):
        try:
            apply_duplicates(tables, spec, rng, config)
        except Exception as e:  # noqa: BLE001 - a failed pass warns and leaves the table as generated
            warn(f"Duplicates on '{spec.table}' failed ({e}); "
                          f"table left as generated.",
            ConformanceWarning,)
    return tables


def dynamics_tables(config: Any) -> set:
    """Tables that must be buffered because a dynamics pass rewrites them."""
    out: set = set()
    for spec in (getattr(config, "retention", None) or []):
        out.add(spec.table)
        out.add(spec.cohort_table)
    for spec in (getattr(config, "missingness", None) or []):
        out.add(spec.table)
    for spec in (getattr(config, "time_grids", None) or []):
        out.add(spec.table)
    for spec in (getattr(config, "duplicates", None) or []):
        out.add(spec.table)
    for spec in (getattr(config, "outliers", None) or []):
        out.add(spec.table)
    for spec in (getattr(config, "typos", None) or []):
        out.add(spec.table)
    for spec in (getattr(config, "late_arrivals", None) or []):
        out.add(spec.table)
    return out
