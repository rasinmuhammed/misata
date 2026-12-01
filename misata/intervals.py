"""Intervals: where each thing is, and when.

Three guarantees about rows that occupy a span of time ``[start, end)``:

- ``no_overlap``: an entity's own intervals never overlap. A resident is in
  one place at a time. An overlap is resolved by moving the later interval
  forward to where the earlier one ends, keeping its duration.
- ``capacity``: a shared resource never holds more concurrent intervals than
  its capacity. Overflow is resolved by moving the row to another resource
  the relationship allows, keeping its times.
- containment: a child's moment lies inside its parent's span. A temporal
  relationship with ``parent_time`` keeps ``child_time >= parent_time``;
  adding ``parent_end`` also keeps ``child_time <= parent_end``.

They run after time grids, because a grid moves timestamps forward and can
push a parent's start past a child that was placed after it. Containment
re-establishes every declared temporal relationship on the final clocks, so a
grid can no longer silently break one.

Each resolution respects the declared aggregates on the timestamp it moves: a
value is never moved out of its outcome-curve or rate-curve period. When a
guarantee and a declared aggregate cannot both hold, the aggregate wins, a
``ConformanceWarning`` says how many rows yielded, and ``coherence_audit``
reports them.
"""

from __future__ import annotations

import heapq
from typing import Any, Dict, List, Optional, Set, Tuple

import numpy as np
import pandas as pd

from misata.dynamics import NS_PER_DAY, NS_PER_MINUTE, _from_ns, _to_ns
from misata.exceptions import ConformanceWarning, warn

_NAT = np.iinfo(np.int64).min


def _ns(df: pd.DataFrame, column: str) -> Tuple[np.ndarray, np.ndarray]:
    """Nanoseconds since the epoch, and which values are known."""
    values = pd.to_datetime(df[column], errors="coerce")
    known = values.notna().to_numpy()
    return np.where(known, _to_ns(values), 0), known


def _write_ns(df: pd.DataFrame, column: str, ns: np.ndarray, rows: np.ndarray,
              column_type: Optional[str]) -> None:
    """Write nanosecond values back into ``rows`` of ``column``, keeping a
    ``date`` column a calendar day."""
    stamped = _from_ns(ns[rows])
    if column_type == "date":
        stamped = stamped.dt.floor("D")
    updated = pd.to_datetime(df[column], errors="coerce").copy()
    updated.iloc[rows] = stamped.to_numpy()
    df[column] = updated


def _column_types(config: Any, table: str) -> Dict[str, str]:
    return {c.name: c.type for c in (getattr(config, "columns", None) or {}).get(table, [])}


def _period_keys(config: Any, table: str, column: str,
                 times: pd.Series) -> Optional[np.ndarray]:
    """The declared aggregate periods each timestamp falls in, one column each.

    Covers every exact outcome curve and every rate curve that buckets the
    table by ``column``: a curve contributes its bucket index, a rate curve the
    ordinal of its calendar period. Keys are comparable across calls, so a
    moved value can be checked against where it started. Returns None when no
    declared aggregate reads the column.
    """
    times = pd.to_datetime(pd.Series(times), errors="coerce").reset_index(drop=True)
    from misata.engines import FactEngine

    engine = FactEngine()
    parts: List[np.ndarray] = []
    for curve in getattr(config, "outcome_curves", None) or []:
        if (curve.table != table or curve.time_column != column
                or not engine.curve_has_exact_targets(curve)):
            continue
        # Generation already resolved this curve to place its rows, so it resolves here.
        resolved = engine._resolve_curve(curve, config.get_columns(table))
        bucket = np.full(len(times), -1, dtype=np.int64)
        for i, b in enumerate(resolved.buckets):
            bucket[((times >= b.start) & (times < b.end)).to_numpy()] = i
        parts.append(bucket)
    freq = {"day": "D", "week": "W", "month": "M", "quarter": "Q"}
    for rate in getattr(config, "rate_curves", None) or []:
        if rate.table == table and rate.time_column == column:
            parts.append(pd.PeriodIndex(times, freq=freq[rate.time_unit]).asi8)
    return np.column_stack(parts) if parts else None


def _same_period(config: Any, table: str, column: str,
                 before: np.ndarray, after: np.ndarray) -> np.ndarray:
    """Whether each moved value stays in every declared period it started in."""
    old = _period_keys(config, table, column, _from_ns(before))
    if old is None:
        return np.ones(len(before), dtype=bool)
    new = _period_keys(config, table, column, _from_ns(after))
    return np.asarray((old == new).all(axis=1), dtype=bool)


def gap_followers(config: Any, table: str, df: pd.DataFrame, moved: list[str]) -> list[str]:
    """Same-row times derived from ``moved`` columns, in derivation order.

    A column declared with ``after_column`` keeps its gap to its base, so a
    pass that moves the base moves the follower by the same amount; a
    follower of a follower moves too.
    """
    params = _params(config, table)
    moving = set(moved)
    followers: list[str] = []
    grew = True
    while grew:
        grew = False
        for name, p in params.items():
            if (name not in moving and p.get("after_column") in moving
                    and name in df.columns
                    and pd.api.types.is_datetime64_any_dtype(df[name])):
                moving.add(name)
                followers.append(name)
                grew = True
    return followers


_FAR = 2 ** 62
_DERIVED_FROM_PARENT = ("relative_to", "inherits_curve_from")


def _params(config: Any, table: str) -> dict[str, dict]:
    return {c.name: c.distribution_params or {}
            for c in (getattr(config, "columns", None) or {}).get(table, [])}


def declared_window(config: Any, table: str, column: str) -> tuple[int, int] | None:
    """The ``[first, last]`` instants, in ns, a time drawn from its own window can take.

    Only a time drawn from its declared ``start``/``end`` has one: a time
    derived from another (``after_column``) or from its parent (``relative_to``,
    ``inherits_curve_from``) is not bounded by a window it also carries. An
    end at midnight covers the whole of that day.
    """
    p = _params(config, table).get(column, {})
    if not p.get("start") or not p.get("end") or "after_column" in p \
            or any(k in p for k in _DERIVED_FROM_PARENT):
        return None
    try:
        first, last = pd.Timestamp(p["start"]), pd.Timestamp(p["end"])
    except (TypeError, ValueError):
        return None
    if last.normalize() == last:
        last = last + pd.Timedelta(days=1) - pd.Timedelta(1, unit="ns")
    return first.value, last.value


def time_hull(config: Any, table: str, column: str) -> tuple[int, int] | None:
    """The ``[first, last]`` instants, in ns, ``column`` can take as declared, or None.

    A time drawn from its window spans that window; one declared
    ``after_column`` spans its base's hull shifted by the declared gap.
    """
    params = _params(config, table)
    gap_lo = gap_hi = 0
    seen = set()
    while column not in seen:
        seen.add(column)
        base = params.get(column, {}).get("after_column")
        if not base:
            window = declared_window(config, table, column)
            if window is None:
                return None
            return window[0] + gap_lo, window[1] + gap_hi
        gap_lo += int(params[column].get("min_delta_days", 1)) * NS_PER_DAY
        gap_hi += int(params[column].get("max_delta_days", 30)) * NS_PER_DAY
        column = base
    return None


def _row_window(df: pd.DataFrame, config: Any, table: str, column: str,
                t: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """Per row, the instants ``column`` may move to and keep its chain's head in its window.

    A time that follows a head by a fixed gap moves with the head, so the
    head's declared window, shifted by the row's gap to the head, bounds it.
    A row whose head is unknown is not bounded.
    """
    head = _chain_root(config, table, df, column)
    window = declared_window(config, table, head)
    if window is None:
        return None
    offset = np.zeros(len(t), dtype=np.int64)
    known = np.ones(len(t), dtype=bool)
    if head != column:
        head_ns, known = _ns(df, head)
        offset = t - head_ns
    lo = np.where(known, window[0] + offset, -_FAR)
    hi = np.where(known, window[1] + offset, _FAR)
    return lo, hi


def _chain_root(config: Any, table: str, df: pd.DataFrame, column: str) -> str:
    """The column at the head of ``column``'s ``after_column`` chain on ``table``."""
    params = _params(config, table)
    seen = {column}
    while True:
        base = params.get(column, {}).get("after_column")
        if (not base or base in seen or base not in df.columns
                or not pd.api.types.is_datetime64_any_dtype(df[base])):
            return column
        seen.add(base)
        column = base


def _carry_followers(df: pd.DataFrame, config: Any, table: str, moved_column: str,
                     rows: np.ndarray, delta: np.ndarray, *, upstream: bool = True) -> set[str]:
    """Move the ``after_column`` chain of ``moved_column`` by each row's ``delta``.

    Every time declared a fixed gap after another keeps that gap whichever way
    the contained time moved: its followers move with it and, with
    ``upstream``, so do the times it follows, up to the head of the chain. A
    ``date`` counts its gap in calendar days from its base's day, so it moves
    by the days that day moved. Returns the columns moved, so later carrying
    skips them.
    """
    types, params = _column_types(config, table), _params(config, table)
    root = _chain_root(config, table, df, moved_column) if upstream else moved_column
    chain = ([root] if root != moved_column else []) + gap_followers(config, table, df, [root])
    carried = [name for name in chain if name != moved_column]
    start = _ns(df, moved_column)[0][rows]
    moves = {moved_column: (start, start + delta)}
    for name in carried:
        values, known = _ns(df, name)
        base = params.get(name, {}).get("after_column")
        step = delta
        if types.get(name) == "date" and base in moves:
            old, new = moves[base]
            step = _day_of(new) - _day_of(old)
        moves[name] = (values[rows], values[rows] + step)
        sel = rows[known[rows]]
        values[sel] = values[sel] + step[known[rows]]
        _write_ns(df, name, values, sel, types.get(name))
    return set(carried)


def _day_of(ns: np.ndarray) -> np.ndarray:
    """The midnight, in ns, that starts each instant's calendar day."""
    return ns - np.mod(ns, NS_PER_DAY)


def _carry_later(df: pd.DataFrame, moved_column: str, rows: np.ndarray,
                 old: np.ndarray, new: np.ndarray, skip: Set[str]) -> None:
    """Move a row's other timestamps that a forward move would reach.

    A timestamp at or after the moved one, and at or before its new value,
    keeps its gap to it, so the row's internal order survives (the same rule
    ``time_grids`` follows).
    """
    forward = new > old
    if not forward.any():
        return
    rows, old, new = rows[forward], old[forward], new[forward]
    for other in df.columns:
        if other == moved_column or other in skip:
            continue
        if not pd.api.types.is_datetime64_any_dtype(df[other]):
            continue
        o, known = _ns(df.iloc[rows], other)
        follows = known & (o >= old) & (o <= new)
        if not follows.any():
            continue
        shifted = o.copy()
        shifted[follows] = new[follows] + (o[follows] - old[follows])
        updated = df[other].copy()
        updated.iloc[rows[follows]] = _from_ns(shifted[follows]).to_numpy()
        df[other] = updated


# --------------------------------------------------------------------------- #
# no_overlap
# --------------------------------------------------------------------------- #

def apply_no_overlap(tables: Dict[str, pd.DataFrame], spec: Any, config: Any) -> None:
    """Lay each entity's intervals end to end where they overlap."""
    df = tables.get(spec.table)
    needed = {spec.key, spec.start, spec.end}
    if df is None or df.empty or not needed.issubset(df.columns):
        return
    start, s_known = _ns(df, spec.start)
    end, e_known = _ns(df, spec.end)
    usable = s_known & e_known & df[spec.key].notna().to_numpy()
    if not usable.any():
        return
    keys = pd.factorize(df[spec.key], use_na_sentinel=True)[0]
    duration = np.maximum(end - start, 0)
    idx = np.flatnonzero(usable)
    order = idx[np.lexsort((idx, end[idx], start[idx], keys[idx]))]

    new_start = start.copy()
    prev_key, prev_end = -1, _NAT
    for i in order:
        if keys[i] != prev_key:
            prev_key, prev_end = keys[i], _NAT
        s = max(start[i], prev_end)
        new_start[i] = s
        prev_end = s + duration[i]

    moved = np.flatnonzero(usable & (new_start != start))
    if not moved.size:
        return
    keep = _same_period(config, spec.table, spec.start, start[moved], new_start[moved])
    if not keep.all():
        warn(
            f"no_overlap on {spec.table}.{spec.key}: {int((~keep).sum())} interval(s) "
            f"would leave the declared period of {spec.start}; the declared aggregate "
            f"takes precedence and they keep their time. The story audit will "
            f"report them.",
            ConformanceWarning,)
        moved = moved[keep]
    if not moved.size:
        return
    types = _column_types(config, spec.table)
    new_end = new_start + duration
    delta = new_start[moved] - start[moved]
    # The start's declared followers keep their gaps (an end declared after
    # the start among them); an end drawn on its own keeps the duration and
    # carries its own followers.
    carried = _carry_followers(df, config, spec.table, spec.start, moved, delta, upstream=False)
    if spec.end not in carried:
        carried |= _carry_followers(df, config, spec.table, spec.end, moved, delta,
                                    upstream=False)
    _carry_later(df, spec.start, moved, start[moved], new_start[moved], carried | {spec.end})
    _write_ns(df, spec.start, new_start, moved, types.get(spec.start))
    if spec.end not in carried:
        _write_ns(df, spec.end, new_end, moved, types.get(spec.end))
    tables[spec.table] = df


# --------------------------------------------------------------------------- #
# capacity
# --------------------------------------------------------------------------- #

def _relationship_for(config: Any, table: str, column: str) -> Optional[Any]:
    for rel in getattr(config, "relationships", None) or []:
        if rel.child_table == table and rel.child_key == column:
            return rel
    return None


def _filter_mask(parent: pd.DataFrame, filters: Optional[Dict[str, Any]]) -> np.ndarray:
    """Parents a relationship's ``filters`` allow, read the way generation reads them."""
    mask = np.ones(len(parent), dtype=bool)
    for col, want in (filters or {}).items():
        if col not in parent.columns:
            continue
        values = parent[col]
        mask &= (values.isin(want) if isinstance(want, (list, tuple, set))
                 else values == want).to_numpy()
    return mask


def apply_capacity(tables: Dict[str, pd.DataFrame], spec: Any, config: Any,
                   rng: np.random.Generator) -> None:
    """Move rows off full resources onto ones the relationship allows."""
    df = tables.get(spec.table)
    rel = _relationship_for(config, spec.table, spec.resource)
    needed = {spec.resource, spec.start, spec.end}
    if df is None or df.empty or rel is None or not needed.issubset(df.columns):
        return
    parent = tables.get(rel.parent_table)
    if parent is None or rel.parent_key not in parent.columns:
        return
    if spec.capacity_column and spec.capacity_column not in parent.columns:
        return

    parent = parent.drop_duplicates(subset=[rel.parent_key]).reset_index(drop=True)
    pkeys = parent[rel.parent_key].to_numpy()
    if spec.capacity_column:
        caps = pd.to_numeric(parent[spec.capacity_column], errors="coerce")
        cap = np.where(caps.isna(), np.iinfo(np.int64).max,
                       caps.fillna(0).clip(lower=0).astype(np.int64)).astype(np.int64)
    else:
        cap = np.full(len(parent), int(spec.capacity), dtype=np.int64)

    # Which resources each row may move to: those passing the relationship's
    # filters, agreeing on its partition columns, and (with parent_time)
    # already existing when the interval starts.
    allowed = _filter_mask(parent, rel.filters)
    part_cols = [c for c in (rel.partition_by or []) if c in parent.columns and c in df.columns]
    if part_cols:
        parent_class = pd.MultiIndex.from_frame(parent[part_cols].astype(object)).factorize()[0] \
            if len(part_cols) > 1 else pd.factorize(parent[part_cols[0]])[0]
        class_index = {tuple(parent[part_cols].iloc[i].astype(object)): int(parent_class[i])
                       for i in range(len(parent))}
        row_class = np.array([class_index.get(tuple(r), -1)
                              for r in df[part_cols].astype(object).itertuples(index=False)],
                             dtype=np.int64)
    else:
        parent_class = np.zeros(len(parent), dtype=np.int64)
        row_class = np.zeros(len(df), dtype=np.int64)
    born = None
    if rel.parent_time and rel.parent_time in parent.columns:
        born, born_known = _ns(parent, rel.parent_time)
        born = np.where(born_known, born, _NAT)

    position = {k: i for i, k in enumerate(pkeys)}
    resource = np.array([position.get(k, -1) for k in df[spec.resource].to_numpy()], dtype=np.int64)
    start, s_known = _ns(df, spec.start)
    end, e_known = _ns(df, spec.end)
    usable = s_known & e_known & (resource >= 0) & (end > start)
    idx = np.flatnonzero(usable)
    order = idx[np.lexsort((idx, start[idx]))]

    occupancy = np.zeros(len(parent), dtype=np.int64)
    active: List[Tuple[int, int]] = []
    assigned = resource.copy()
    unplaced = 0
    for i in order:
        s = start[i]
        while active and active[0][0] <= s:
            occupancy[heapq.heappop(active)[1]] -= 1
        r = assigned[i]
        if occupancy[r] >= cap[r]:
            room = (occupancy < cap) & allowed & (parent_class == row_class[i])
            if born is not None:
                room &= born <= s
            free = np.flatnonzero(room)
            if free.size:
                r = int(free[rng.integers(free.size)])
                assigned[i] = r
            else:
                unplaced += 1
        occupancy[r] += 1
        heapq.heappush(active, (int(end[i]), int(r)))

    if unplaced:
        warn(
            f"capacity on {spec.table}.{spec.resource}: {unplaced} interval(s) found "
            f"no allowed {rel.parent_table} with room; they keep their resource and "
            f"exceed its capacity. The story audit will report them.",
            ConformanceWarning,)
    changed = np.flatnonzero(assigned != resource)
    if changed.size:
        values = df[spec.resource].to_numpy(dtype=object, copy=True)
        values[changed] = pkeys[assigned[changed]]
        df[spec.resource] = pd.Series(values, index=df.index).astype(df[spec.resource].dtype)
        tables[spec.table] = df


# --------------------------------------------------------------------------- #
# containment
# --------------------------------------------------------------------------- #

def _grid_for(config: Any, table: str, column: str) -> Optional[Any]:
    for spec in getattr(config, "time_grids", None) or []:
        if spec.table == table and spec.column == column:
            return spec
    return None


def _ceil_to(ns: np.ndarray, step: int) -> np.ndarray:
    return -(-ns // step) * step


def _contained_times(lower: np.ndarray, upper: Optional[np.ndarray], step: int,
                     rng: np.random.Generator) -> Tuple[np.ndarray, np.ndarray]:
    """A moment inside ``[lower, upper]`` on a ``step`` grid, per row.

    With an upper bound the moment is drawn uniformly over the slots the span
    offers; without, it is the first slot at or after ``lower``. Returns the
    moments and which rows had a slot at all.
    """
    first = _ceil_to(lower, step)
    if upper is None:
        return first, np.ones(len(lower), dtype=bool)
    last = (upper // step) * step
    ok = last >= first
    slots = np.where(ok, (last - first) // step + 1, 1)
    pick = (rng.random(len(lower)) * slots).astype(np.int64)
    return first + np.minimum(pick, slots - 1) * step, ok


def _relationship_depth(config: Any) -> Dict[str, int]:
    """Each table's depth in the relationship graph, roots first."""
    rels = getattr(config, "relationships", None) or []
    depth: Dict[str, int] = {}

    def visit(table: str, seen: frozenset) -> int:
        if table in depth:
            return depth[table]
        parents = [r.parent_table for r in rels
                   if r.child_table == table and r.parent_table not in seen and r.parent_table != table]
        depth[table] = 1 + max((visit(p, seen | {table}) for p in parents), default=-1)
        return depth[table]

    for t in getattr(config, "tables", None) or []:
        visit(t.name, frozenset())
    return depth


def end_is_whole_day(config: Any, rel: Any) -> bool:
    """Whether ``rel``'s ``parent_end`` is a date, so the span runs through the whole end day.

    A policy whose cover ends on 2024-12-31 covers a claim filed at 15:00
    that day: a date end bounds the day, not its first instant.
    """
    return bool(rel.parent_end) and \
        _column_types(config, rel.parent_table).get(rel.parent_end) == "date"


def contained_relationships(config: Any) -> List[Any]:
    """Temporal relationships whose child moment lives on the child table."""
    return [r for r in getattr(config, "relationships", None) or []
            if r.parent_time and r.child_time and not r.child_time_table]


def owed_window(config: Any, rel: Any) -> tuple[pd.Timestamp, pd.Timestamp] | None:
    """The declared window of ``rel``'s child time when its parents owe children only within it.

    Under containment (``parent_end`` with temporal eligibility) a child
    happens inside its parent's span, so ``min_children`` is owed only by the
    parents whose span meets the child time's declared window: an account
    closed before the transactions begin can have none. Returns the window's
    first and last instants (a date end covers its whole day), or None when
    every parent is owed children.
    """
    if not (rel.parent_end and rel.parent_time and rel.child_time) or rel.child_time_table:
        return None
    columns = {c.name: c for c in (getattr(config, "columns", None) or {}).get(rel.child_table, [])}
    column = columns.get(rel.child_time)
    params = (column.distribution_params or {}) if column is not None else {}
    if params.get("start") is None or params.get("end") is None:
        return None
    try:
        start, end = pd.Timestamp(params["start"]), pd.Timestamp(params["end"])
    except (TypeError, ValueError):
        return None
    if end == end.normalize():
        end = end + pd.Timedelta(days=1) - pd.Timedelta(1, unit="ns")
    return start, end


def every_parent_in_force(config: Any, rel: Any) -> bool:
    """Whether the declarations put every parent in force over :func:`owed_window`.

    True when the parents all start by the window's end (``parent_time``
    declared to end by then) and none ends before it starts (``parent_end``
    declared to start no earlier); then every parent owes children and
    their number is known before generation.
    """
    window = owed_window(config, rel)
    if window is None:
        return False
    columns = {c.name: c for c in (getattr(config, "columns", None) or {}).get(rel.parent_table, [])}
    born = (columns[rel.parent_time].distribution_params or {}) if rel.parent_time in columns else {}
    ends = (columns[rel.parent_end].distribution_params or {}) if rel.parent_end in columns else {}
    try:
        born_by = pd.Timestamp(born["end"])
        ends_from = pd.Timestamp(ends["start"])
    except (KeyError, TypeError, ValueError):
        return False
    return bool(born_by <= window[1] and ends_from >= window[0].normalize())


def owed_parents(config: Any, rel: Any, parents: pd.DataFrame) -> pd.Series | None:
    """Which of ``parents`` owe ``rel``'s children (see :func:`owed_window`), or None for all.

    A parent is owed children when its span ``[parent_time, parent_end]``
    meets the window; a parent with no end is in force from its start on.
    """
    window = owed_window(config, rel)
    if window is None or rel.parent_time not in parents.columns:
        return None
    first, last = window
    born = pd.to_datetime(parents[rel.parent_time], errors="coerce")
    ends = pd.to_datetime(parents[rel.parent_end], errors="coerce") \
        if rel.parent_end in parents.columns else pd.Series(pd.NaT, index=parents.index)
    if end_is_whole_day(config, rel):
        ends = ends.dt.normalize() + pd.Timedelta(days=1) - pd.Timedelta(1, unit="ns")
    return (born.isna() | (born <= last)) & (ends.isna() | (ends >= first))


def posted_times(config: Any) -> set[tuple[str, str]]:
    """The ``(table, column)`` times a ledger posted from sources reads."""
    return {(source.table, source.time_column)
            for spec in getattr(config, "stock_flows", None) or []
            if getattr(spec, "sourced", False) for source in spec.sources}


def posted_contained_relationships(config: Any) -> list[Any]:
    """Contained relationships whose child moment a posted ledger reads.

    Their containment runs before the ledger is posted, so the postings land
    in the periods of the final, contained times.
    """
    posted = posted_times(config)
    return [rel for rel in contained_relationships(config)
            if (rel.child_table, rel.child_time) in posted]


def _step_for(config: Any, rel: Any, types: dict[str, str]) -> int:
    """The slot a contained time is placed on: a day, its time grid, or a second."""
    grid = _grid_for(config, rel.child_table, rel.child_time)
    if types.get(rel.child_time) == "date":
        return NS_PER_DAY
    if grid is not None:
        return int(grid.minute_grid) * NS_PER_MINUTE
    return 10 ** 9


def _warn_unplaced(rel: Any, outside_window: int, outside_period: int) -> None:
    """Warn once per relationship about rows that keep a time outside their parent's span."""
    if outside_window:
        warn(
            f"{rel.parent_table}->{rel.child_table}: {outside_window} row(s) have a "
            f"parent span that does not meet the declared window of {rel.child_time} "
            f"(or of the time it follows); they keep their time, outside the span, and "
            f"the certificate's containment check reports them. Widen the window or "
            f"the parents' spans so they overlap.",
            ConformanceWarning,)
    if outside_period:
        warn(
            f"{rel.parent_table}->{rel.child_table}: {outside_period} row(s) cannot be "
            f"placed inside their parent's span without leaving the declared period "
            f"or grid of {rel.child_time}; they keep their time. The story audit "
            f"will report them.",
            ConformanceWarning,)


def apply_containment(tables: Dict[str, pd.DataFrame], config: Any,
                      rng: np.random.Generator, *, posted: bool = False) -> None:
    """Keep every child's moment inside its parent's declared span.

    Parents are settled before their children, so a chain of contained
    relationships resolves top-down in one pass. A date ``parent_end``
    admits any moment of its day. With ``posted`` only the relationships a
    posted ledger reads are applied (see ``posted_contained_relationships``);
    without it, every other one.
    """
    depth = _relationship_depth(config)
    early = posted_contained_relationships(config)
    chosen = early if posted else [rel for rel in contained_relationships(config)
                                   if rel not in early]
    rels = sorted(chosen,
                  key=lambda r: (depth.get(r.parent_table, 0), r.child_table, r.child_key))
    for rel in rels:
        child, parent = tables.get(rel.child_table), tables.get(rel.parent_table)
        if child is None or parent is None or child.empty or parent.empty:
            continue
        if (rel.child_key not in child.columns or rel.child_time not in child.columns
                or rel.parent_key not in parent.columns or rel.parent_time not in parent.columns):
            continue
        if rel.parent_end and rel.parent_end not in parent.columns:
            continue
        lookup = parent.drop_duplicates(subset=[rel.parent_key]).set_index(rel.parent_key)
        p_start = pd.to_datetime(child[rel.child_key].map(lookup[rel.parent_time]), errors="coerce")
        lower = np.where(p_start.notna(), _to_ns(p_start), 0)
        t, t_known = _ns(child, rel.child_time)
        known = p_start.notna().to_numpy() & t_known
        upper = None
        if rel.parent_end:
            p_end = pd.to_datetime(child[rel.child_key].map(lookup[rel.parent_end]), errors="coerce")
            known = known & p_end.notna().to_numpy()
            upper = np.where(p_end.notna(), _to_ns(p_end), 0)
            if end_is_whole_day(config, rel):
                upper = upper + (NS_PER_DAY - 1)

        bad = known & (t < lower)
        if upper is not None:
            bad = bad | (known & (t > upper))
        rows = np.flatnonzero(bad)
        if not rows.size:
            continue

        types = _column_types(config, rel.child_table)
        lo, hi = lower[rows], None if upper is None else upper[rows]
        window = _row_window(child, config, rel.child_table, rel.child_time, t)
        if window is not None:
            lo = np.maximum(lo, window[0][rows])
            hi = None if hi is None else np.minimum(hi, window[1][rows])
        new, ok = _contained_times(lo, hi, _step_for(config, rel, types), rng)
        fits = ok & (new <= (window[1][rows] if window is not None else _FAR))
        ok = fits & _same_period(config, rel.child_table, rel.child_time, t[rows], new)
        _warn_unplaced(rel, int((~fits).sum()), int((fits & ~ok).sum()))
        rows, new = rows[ok], new[ok]
        if not rows.size:
            continue
        followers = _carry_followers(child, config, rel.child_table, rel.child_time,
                                     rows, new - t[rows])
        _carry_later(child, rel.child_time, rows, t[rows], new, followers)
        full = t.copy()
        full[rows] = new
        _write_ns(child, rel.child_time, full, rows, types.get(rel.child_time))
        tables[rel.child_table] = child


# --------------------------------------------------------------------------- #
# entry points
# --------------------------------------------------------------------------- #

def _rewritten_times(config: Any) -> Set[Tuple[str, str]]:
    """Timestamp columns a pass rewrites after their table was generated."""
    out = {(g.table, g.column) for g in getattr(config, "time_grids", None) or []}
    for spec in getattr(config, "no_overlap", None) or []:
        out |= {(spec.table, spec.start), (spec.table, spec.end)}
    return out


def interval_tables(config: Any) -> Set[str]:
    """Tables these passes rewrite or read whole, so generation buffers them."""
    out: Set[str] = set()
    for spec in getattr(config, "no_overlap", None) or []:
        out.add(spec.table)
    for spec in getattr(config, "capacity", None) or []:
        out.add(spec.table)
        rel = _relationship_for(config, spec.table, spec.resource)
        if rel is not None:
            out.add(rel.parent_table)
    rewritten = _rewritten_times(config)
    posted = posted_times(config)
    for rel in contained_relationships(config):
        if (rel.parent_end or rel.max_children is not None
                or (rel.parent_table, rel.parent_time) in rewritten
                or (rel.child_table, rel.child_time) in posted):
            out |= {rel.parent_table, rel.child_table}
    return out


def apply_intervals(tables: Dict[str, pd.DataFrame], config: Any,
                    rng: np.random.Generator) -> None:
    """Timelines, then capacities, then containment, on the final clocks."""
    for spec in getattr(config, "no_overlap", None) or []:
        try:
            apply_no_overlap(tables, spec, config)
        except Exception as e:  # noqa: BLE001 - a failed pass warns and leaves the table as generated
            warn(f"no_overlap on '{spec.table}' failed ({e}); table left as generated.",
                 ConformanceWarning)
    for spec in getattr(config, "capacity", None) or []:
        try:
            apply_capacity(tables, spec, config, rng)
        except Exception as e:  # noqa: BLE001 - a failed pass warns and leaves the table as generated
            warn(f"capacity on '{spec.table}' failed ({e}); table left as generated.",
                 ConformanceWarning)
    try:
        apply_containment(tables, config, rng)
    except Exception as e:  # noqa: BLE001 - a failed pass warns and leaves the tables as generated
        warn(f"temporal containment failed ({e}); tables left as generated.",
             ConformanceWarning)
