"""Entity lifecycles: declare the state machine, and make the history legal.

A status column beside a scatter of per-state timestamps is the most common
shape in operational data and the most commonly wrong. An "active" subscription
with a cancellation date, a "cancelled" order with a delivery time, a "returned"
order missing the shipment it must have had: every one of those is the same
defect, a row whose columns describe a history that could not have happened.

The fix is not more rules. Enumerating ``when_then`` implications pair by pair
grows quadratically and still cannot express ordering along a path. Declaring
the machine once gives every implication for free:

    for a row in state S, let P be one route from initial to S. Then
      * every state in P with a timestamp column has it populated,
      * those timestamps ascend in path order,
      * every state NOT in P has its timestamp NULL,
      * the whole chain postdates ``start_column``.

A state reachable several ways splits its rows across those routes in exact
counts (see :meth:`misata.schema.Lifecycle.routes_to`), so some cancelled
orders shipped first and some did not. That is the entire contract, and it is
what :func:`apply_lifecycles` enforces and ``coherence_audit`` re-checks
independently.

Why this runs during the owning table's generation rather than in the
post-generation pass: rewriting ``status`` changes which parents are eligible
for a filtered relationship (``shipments`` only attach to shipped orders). The
children must therefore see the final states, so the lifecycle is applied as
soon as the parent table is complete and its context is refreshed before any
child is generated.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd

from misata.exceptions import ConformanceWarning, warn

NS_PER_DAY = 86_400_000_000_000
NS_PER_SECOND = 1_000_000_000


def largest_remainder(n: int, shares: List[float]) -> List[int]:
    """Split ``n`` into integer counts as close to ``n * share`` as integers
    allow: each count is the floor of its exact value, and the largest
    fractional parts take the rows left over, earlier entries winning ties."""
    exact = [n * share for share in shares]
    counts = [int(np.floor(v)) for v in exact]
    order = sorted(range(len(exact)), key=lambda i: exact[i] - counts[i], reverse=True)
    for i in order[: n - sum(counts)]:
        counts[i] += 1
    return counts


def _allocate_states(
    n: int,
    states: List[str],
    weights: Optional[Dict[str, float]],
    rng: np.random.Generator,
) -> np.ndarray:
    """Assign a state to each of ``n`` rows.

    Counts come from largest-remainder allocation so the realised mix matches
    the declared weights as closely as integers allow, rather than only in
    expectation. Positions are then shuffled so state does not correlate with
    row order.
    """
    if not weights:
        counts = {s: n // len(states) for s in states}
        for s in states[: n - sum(counts.values())]:
            counts[s] += 1
    else:
        total = sum(float(w) for w in weights.values())
        if total <= 0:
            raise ValueError("lifecycle weights must sum to a positive number")
        if abs(total - 1.0) > 0.01:
            warn(
                f"Lifecycle weights sum to {total:.4f}, normalising to 1.0.",
                ConformanceWarning,
            )
        counts = dict(zip(states, largest_remainder(
            n, [float(weights.get(s, 0.0)) / total for s in states]), strict=True))

    out = np.empty(n, dtype=object)
    i = 0
    for s in states:
        c = counts.get(s, 0)
        if c:
            out[i : i + c] = s
            i += c
    if i < n:  # defensive: any shortfall goes to the first state
        out[i:] = states[0]
    rng.shuffle(out)
    return out


def apply_lifecycle(
    df: pd.DataFrame,
    spec: Any,
    rng: np.random.Generator,
    date_columns: Iterable[str] = (),
    durations: Mapping[str, np.ndarray] | None = None,
) -> pd.DataFrame:
    """Enforce one lifecycle on a materialised table. Mutates and returns ``df``.

    Timestamps in ``date_columns`` are rounded up to whole days, and every
    state stays at or after the state before it on its path. ``durations``
    maps a state to how long each row stays in it before its next
    transition, in nanoseconds aligned to ``df``'s rows (see
    :func:`duration_ns`); a state it does not name, or a missing value,
    takes the drawn gap.
    """
    days = set(date_columns)
    if df is None or df.empty:
        return df
    if spec.state_column not in df.columns:
        warn(
            f"Lifecycle '{spec.name}': state column '{spec.state_column}' not "
            f"in '{spec.table}'. Skipping.",
            ConformanceWarning,
        )
        return df

    all_states = spec.state_names()

    # Resolve every state's routes up front so an unreachable state is
    # reported once, loudly, rather than producing a row with no legal history.
    paths: Dict[str, List[Tuple[List[str], float]]] = {}
    unreachable: List[str] = []
    for s in all_states:
        routes = spec.routes_to(s)
        if routes:
            paths[s] = routes
        else:
            unreachable.append(s)
    if unreachable:
        warn(
            f"Lifecycle '{spec.name}': state(s) {unreachable} are not reachable "
            f"from '{spec.initial or all_states[0]}' via the declared "
            f"transitions; no rows will be placed in them.",
            ConformanceWarning,
        )
    usable = [s for s in all_states if s in paths]
    if not usable:
        warn(
            f"Lifecycle '{spec.name}': no reachable states. Skipping.",
            ConformanceWarning,
        )
        return df

    weights = spec.weights
    if weights:
        dropped = {k: v for k, v in weights.items() if k not in paths and v}
        if dropped:
            warn(
                f"Lifecycle '{spec.name}': weights given for unreachable "
                f"state(s) {sorted(dropped)}; those shares are redistributed.",
                ConformanceWarning,
            )
        weights = {k: v for k, v in weights.items() if k in paths}

    n = len(df)
    df[spec.state_column] = _allocate_states(n, usable, weights, rng)

    ts_cols = spec.timestamp_columns()
    if not ts_cols:
        return df   # states declared without timestamps: the status mix is the contract

    missing = [c for c in ts_cols if c not in df.columns]
    if missing:
        warn(
            f"Lifecycle '{spec.name}': timestamp column(s) {missing} are not in "
            f"'{spec.table}'; declare them on the table to have them enforced.",
            ConformanceWarning,
        )
        ts_cols = [c for c in ts_cols if c in df.columns]
        if not ts_cols:
            return df

    # Base instant every chain starts from.
    if spec.start_column and spec.start_column in df.columns:
        base = pd.to_datetime(df[spec.start_column], errors="coerce")
        if base.isna().all():
            base = pd.Series(pd.Timestamp("2024-01-01"), index=df.index)
        else:
            base = base.fillna(base.min())
    else:
        pool = [pd.to_datetime(df[c], errors="coerce") for c in ts_cols]
        stacked = pd.concat(pool, axis=1).min(axis=1)
        base = stacked.fillna(pd.Timestamp("2024-01-01"))
    if isinstance(base.dtype, pd.DatetimeTZDtype):
        base = base.dt.tz_convert("UTC").dt.tz_localize(None)
    base_ns = base.astype("datetime64[ns]").astype("int64").to_numpy()

    # Every timestamp column starts empty, then only path states get a value.
    for c in ts_cols:
        df[c] = pd.Series(pd.NaT, index=df.index, dtype="datetime64[ns]")

    # Gaps are whole seconds, as a database would store them.
    max_gap_s = max(int(spec.max_days_per_step), 1) * NS_PER_DAY // NS_PER_SECOND
    room_ns = _room_before_end(spec, base_ns)
    status = df[spec.state_column].to_numpy()

    for state, routes in paths.items():
        rows = np.flatnonzero(status == state)
        if not len(rows):
            continue
        if len(routes) == 1:
            groups = [(rows, routes[0][0])]
        else:
            # Exact route counts within the state, on rows chosen at random.
            counts = largest_remainder(len(rows), [share for _, share in routes])
            ends = np.cumsum(counts)[:-1]
            groups = list(zip(np.split(rng.permutation(rows), ends),
                              (path for path, _ in routes), strict=True))
        for members, path in groups:
            if len(members):
                _stamp_route(df, spec, path, members, base_ns, max_gap_s, days, rng, room_ns,
                             durations)

    return df


def duration_ns(values: Any, unit: str) -> np.ndarray:
    """Durations drawn in ``unit`` as whole-second nanoseconds, NaN where missing.

    A duration is at least one second, so the state after it is entered
    strictly later, as every drawn gap is.
    """
    from misata.schema import DURATION_UNITS

    seconds = pd.to_numeric(pd.Series(np.asarray(values, dtype=object)), errors="coerce")
    seconds = np.maximum(np.round(seconds.to_numpy(dtype=float) * DURATION_UNITS[unit]), 1.0)
    return seconds * NS_PER_SECOND


def _room_before_end(spec: Any, base_ns: np.ndarray) -> Optional[np.ndarray]:
    """Per row, the nanoseconds from its base instant to the lifecycle's ``end``.

    ``None`` when no end is declared or routes stop at it rather than
    compress into it; never negative, so a row whose base lies past the end
    enters every state at its base.
    """
    end = getattr(spec, "end", None)
    if end is None or getattr(spec, "overrun", "compress") == "stop":
        return None
    return np.maximum(pd.Timestamp(end).value - base_ns, 0)


def _stamp_route(
    df: pd.DataFrame,
    spec: Any,
    path: List[str],
    rows: np.ndarray,
    base_ns: np.ndarray,
    max_gap_s: int,
    days: set,
    rng: np.random.Generator,
    room_ns: Optional[np.ndarray] = None,
    durations: Mapping[str, np.ndarray] | None = None,
) -> None:
    """Write the timestamps of ``path`` on ``rows``, ascending from each
    row's base instant, with whole-second gaps of at most ``max_gap_s``.

    A state named in ``durations`` is left after the row's own duration
    instead of a drawn gap. With ``room_ns`` (see :func:`_room_before_end`),
    a route that would run past the lifecycle's end has its gaps scaled
    down to end within it; when routes stop at the end instead, the row
    stays in the last state it entered by then (see :func:`_stop_at_end`).
    """
    mask = np.zeros(len(df), dtype=bool)
    mask[rows] = True
    # Gaps for this group's whole path in one draw, then a running sum so
    # the timestamps ascend strictly in path order.
    gaps = rng.integers(1, max_gap_s, size=(len(rows), len(path))) * NS_PER_SECOND
    durations = durations or {}
    for i, left in enumerate(path[:-1], start=1):
        if left in durations:
            stay = durations[left][mask]
            gaps[:, i] = np.where(np.isnan(stay), gaps[:, i], stay).astype(np.int64)
    gaps[:, 0] = 0                      # entering the initial state is the base instant
    offsets = np.cumsum(gaps, axis=1)
    if room_ns is not None:
        offsets = _within(offsets, room_ns[mask], days, base_ns[mask], rng)
    entered = np.empty((len(rows), len(path)), dtype=np.int64)
    previous = base_ns[mask]
    for i, pstate in enumerate(path):
        vals = base_ns[mask] + offsets[:, i]
        if spec.timestamp_of(pstate) in days:
            vals = -(-vals // NS_PER_DAY) * NS_PER_DAY
        previous = entered[:, i] = np.maximum(vals, previous)
    reached = _stop_at_end(df, spec, path, mask, entered)
    for i, pstate in enumerate(path):
        col = spec.timestamp_of(pstate)
        if col and col in df.columns:
            stamps = entered[:, i].view("datetime64[ns]")
            df.loc[mask, col] = pd.to_datetime(np.where(reached > i, stamps, np.datetime64("NaT", "ns")))


def _stop_at_end(df: pd.DataFrame, spec: Any, path: list[str], mask: np.ndarray,
                 entered: np.ndarray) -> np.ndarray:
    """How many states of ``path`` each row reaches, writing the state it stops in.

    Every row reaches its whole route unless routes stop at the
    lifecycle's ``end``: then a row reaches the states it entered by the
    end, always the initial one, and its state column becomes the last of
    them.
    """
    if getattr(spec, "overrun", "compress") != "stop" or spec.end is None:
        return np.full(len(entered), len(path))
    reached = np.maximum((entered <= pd.Timestamp(spec.end).value).sum(axis=1), 1)
    df.loc[mask, spec.state_column] = np.asarray(path, dtype=object)[reached - 1]
    return reached


def _within(offsets: np.ndarray, room: np.ndarray, days: set, base: np.ndarray,
            rng: np.random.Generator) -> np.ndarray:
    """``offsets`` scaled per row so the route's last state falls within ``room``.

    A route that would overrun ends at a uniform point of its room rather
    than at the end itself, so the end gathers no pile of rows. Scaled
    offsets are whole seconds; when any timestamp is a date, which is
    rounded up to its day, room is measured to the last whole day so the
    rounding cannot carry a state past the end.
    """
    total = offsets[:, -1].astype(float)
    if days:
        room = np.maximum((base + room) // NS_PER_DAY * NS_PER_DAY - base, 0)
    landing = room * rng.random(len(room))
    scale = np.where(total > room, landing / np.where(total > 0, total, 1.0), 1.0)
    scaled = np.floor(offsets * scale[:, None] / NS_PER_SECOND).astype(np.int64) * NS_PER_SECOND
    return np.maximum.accumulate(scaled, axis=1)


def apply_lifecycles(
    tables: Dict[str, pd.DataFrame],
    config: Any,
    rng: np.random.Generator,
    date_columns: Iterable[str] = (),
    durations: Mapping[str, Mapping[str, np.ndarray]] | None = None,
) -> Dict[str, pd.DataFrame]:
    """Apply every declared lifecycle whose table is present.

    ``durations`` maps a lifecycle's name to its states' durations, in the
    form :func:`apply_lifecycle` takes them, so two lifecycles whose states
    share a name keep their own.
    """
    for spec in (getattr(config, "lifecycles", None) or []):
        df = tables.get(spec.table)
        if df is None:
            continue
        try:
            tables[spec.table] = apply_lifecycle(df, spec, rng, date_columns,
                                                 (durations or {}).get(spec.name))
        except Exception as e:  # noqa: BLE001 - a failed lifecycle warns and leaves the table as generated
            warn(
                f"Lifecycle '{spec.name}' could not be applied ({e}); "
                f"'{spec.table}' is left as generated.",
                ConformanceWarning,
            )
    return tables


def lifecycles_for_table(config: Any, table_name: str) -> List[Any]:
    return [
        s for s in (getattr(config, "lifecycles", None) or [])
        if s.table == table_name
    ]
