"""Foreign keys: which parent each child row points at.

:class:`ForeignKeysMixin` draws child keys from the parents already
generated: popularity weights, temporal eligibility (a child only points at
a parent that exists at the child's time), partitions, ``max_children``
bounds, ``min_children`` coverage, ``first_child`` pins, unique keys and self-references. It reads
the key stores that :class:`~misata.simulator.DataSimulator` fills as it
generates each parent table.
"""

import re
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Optional, Tuple

import numpy as np
import pandas as pd

from misata.dynamics import NS_PER_DAY
from misata.exceptions import ConformanceWarning, MisataError, warn
from misata.intervals import end_is_whole_day
from misata.schema import Relationship
from misata.simulator._helpers import (
    _MISSING,
    _NAT,
    _UNDATED,
    _Eligibility,
    _end_map,
    _first_ns,
    _in_force,
    _ns_of,
    _parent_match,
    _ParentSpans,
    _Pins,
    _prefix_draw,
    _reachable_first,
)
from misata.simulator._host import SimulatorHost


def _rows_open_to(parent: Any, positions: np.ndarray, eligibility: _Eligibility | None,
                  partition: tuple[dict[Any, Any], np.ndarray] | None) -> np.ndarray:
    """The rows of ``positions``, in that order, that ``parent`` may take.

    A row qualifies when ``parent`` is in force at its moment and, under a
    partition, the row lies in the parent's partition; the partition's child
    values are an object array, built once by the caller.
    """
    keep = np.ones(len(positions), dtype=bool)
    if eligibility is not None:
        born, child_ns, ended = eligibility
        moments = child_ns[positions]
        start, end = born.get(parent), ended.get(parent)
        if start is not None:
            keep &= moments >= start
        if end is not None:
            keep &= (moments == _UNDATED) | (moments <= end)
    if partition is not None:
        parent_part, child_part = partition
        want = parent_part.get(parent, _MISSING)
        if want is not _MISSING:
            keep &= child_part[positions] == want
    return positions[keep]


def _place_on_donors(values: np.ndarray, owed: list, positions: np.ndarray, batch: Any,
                     count: Callable[[Any], int], floor: Callable[[Any], int],
                     eligibility: _Eligibility | None,
                     partition: tuple[dict[Any, Any], np.ndarray] | None) -> list:
    """Give each ``owed`` parent the first row in ``positions`` it may take; return the rest.

    A row qualifies when the parent is in force at its moment, shares its
    partition, and the row's current parent holds more than its
    ``floor``. Nothing is drawn, so the rows a covered schema generates
    do not depend on whether this pass ran.
    """
    if not owed:
        return []
    if partition is not None:
        partition = (partition[0], np.asarray(partition[1], dtype=object))
    codes, parents = pd.factorize(values, use_na_sentinel=False)
    spare = np.array([count(p) > floor(p) for p in parents], dtype=bool)[codes]
    unplaced: list = []
    for parent in owed:
        open_ = _rows_open_to(parent, positions, eligibility, partition)
        open_ = open_[spare[open_]]
        if not len(open_):
            unplaced.append(parent)
            continue
        pos = open_[0]
        donor = values[pos]
        batch[donor] -= 1
        values[pos] = parent
        batch[parent] += 1
        # The taken row now belongs to a parent still at or under its minimum,
        # and its donor's other rows stop being spare once it reaches its own.
        spare[pos] = False
        if count(donor) <= floor(donor):
            spare[codes == codes[pos]] = False
    return unplaced


class _Pool:
    """Open slots over parents in start order, with a weighted draw and a forward search.

    Two Fenwick trees, one over the open parents' weights and one over the
    count of open parents, give a draw among the open parents of any prefix
    in proportion to weight and the first open parent at or after any
    position, each in O(log n). A parent closes once and never reopens.
    """

    def __init__(self, weights: np.ndarray, open_: np.ndarray):
        self._size = len(weights)
        self._weight = np.where(open_, weights, 0.0).astype(float)
        self._open = open_.astype(bool).copy()
        self._weights = self._tree(self._weight)
        self._counts = self._tree(self._open.astype(float))
        self._top = 1 << max(self._size.bit_length() - 1, 0)

    def _tree(self, leaves: np.ndarray) -> np.ndarray:
        """The Fenwick tree of ``leaves``: node ``i`` sums the ``i & -i`` leaves ending at ``i``."""
        running = np.concatenate(([0.0], np.cumsum(leaves, dtype=float)))
        nodes = np.arange(1, self._size + 1)
        return np.concatenate(([0.0], running[nodes] - running[nodes - (nodes & -nodes)]))

    @staticmethod
    def _total(tree: np.ndarray, end: int) -> float:
        out = 0.0
        while end > 0:
            out += tree[end]
            end -= end & -end
        return out

    def _first_above(self, tree: np.ndarray, target: float) -> int:
        """The first position whose running total exceeds ``target``."""
        pos, step = 0, self._top
        while step:
            nxt = pos + step
            if nxt <= self._size and tree[nxt] <= target:
                target -= tree[nxt]
                pos = nxt
            step >>= 1
        return pos

    def close(self, pos: int) -> None:
        if not self._open[pos]:
            return
        weight, self._weight[pos], self._open[pos] = self._weight[pos], 0.0, False
        i = pos + 1
        while i <= self._size:
            self._weights[i] -= weight
            self._counts[i] -= 1.0
            i += i & -i

    def draw(self, end: int, u: float) -> int | None:
        """An open parent among the first ``end``, in proportion to weight; None when none is open."""
        opened = self._total(self._counts, end)
        if opened < 0.5:
            return None
        total = self._total(self._weights, end)
        pos = self._first_above(self._weights, u * total) if total > 0 else self._size
        if pos < end and self._open[pos]:
            return pos
        return self._first_above(self._counts, opened - 1.5)

    def first_open(self, start: int) -> int | None:
        """The first open parent at or after ``start``, or None."""
        before = self._total(self._counts, start)
        if self._total(self._counts, self._size) - before < 0.5:
            return None
        return self._first_above(self._counts, before + 0.5)


@dataclass(frozen=True)
class _Timeline:
    """A relationship's parents in start order, and how many had started by each row's moment."""

    ids: np.ndarray
    starts: np.ndarray
    weights: np.ndarray
    reach: np.ndarray
    eligibility: _Eligibility

    @classmethod
    def of(cls, parent_ids: np.ndarray, eligibility: _Eligibility,
           popularity: np.ndarray | None) -> "_Timeline":
        births, child_ns, _ends = eligibility
        starts = np.array([births.get(pid, _NAT) for pid in parent_ids], dtype=np.int64)
        order = np.argsort(starts, kind="stable")
        weights = (np.ones(len(parent_ids)) if popularity is None
                   else np.asarray(popularity, dtype=float))
        return cls(ids=np.asarray(parent_ids)[order], starts=starts[order],
                   weights=weights[order], eligibility=eligibility,
                   reach=np.searchsorted(starts[order], child_ns, side="right"))

    def positions(self, values: np.ndarray) -> np.ndarray:
        """Each key's position in start order, -1 for a key that is not a parent."""
        return pd.Index(self.ids).get_indexer(np.asarray(values))

    def takes(self, pos: int, row: int) -> bool:
        """Whether the parent at ``pos`` is in force at ``row``'s moment."""
        return pos < self.reach[row] and _in_force(self.eligibility, self.ids[pos], row)


class _Settlement:
    """One batch of rows settled along the timeline under a maximum and a minimum.

    ``owed`` is each parent's shortfall below its minimum and ``missing`` the
    part of it that no unsettled row drew, which is what the rows that do
    not keep their draw have to cover.
    """

    def __init__(self, timeline: _Timeline, held: np.ndarray, owed: np.ndarray,
                 drawn: np.ndarray, cap: int, remaining: int):
        self.timeline, self.cap, self.remaining = timeline, cap, remaining
        self.count, self.owed = held.copy(), owed.copy()
        self.future = np.bincount(drawn[drawn >= 0], minlength=len(held))
        self.missing = np.maximum(self.owed - self.future, 0)
        self.total_owed, self.total_missing = int(self.owed.sum()), int(self.missing.sum())
        self.room = _Pool(timeline.weights, held < cap)
        self.owing = _Pool(timeline.weights, self.owed > 0)
        self.uncovered = _Pool(timeline.weights, self.missing > 0)
        self.ends = bool(timeline.eligibility[2])
        self.unplaced = 0

    def run(self, drawn: np.ndarray, u: np.ndarray) -> np.ndarray:
        """The parent position of every row, given each row's drawn position and two uniforms."""
        moments = self.timeline.eligibility[1]
        picks = np.empty(len(drawn), dtype=np.int64)
        for row in np.lexsort((np.arange(len(drawn)), moments)):
            d = int(drawn[row])
            if d >= 0:
                self.future[d] -= 1
            pick = d if d >= 0 and self.owed[d] else self._choose(int(row), d, u[row])
            picks[row] = pick
            self._take(pick, kept=pick == d)
            self.remaining = max(self.remaining - 1, 1)
        return picks

    def _take(self, pick: int, *, kept: bool) -> None:
        self.count[pick] += 1
        if self.count[pick] >= self.cap:
            self.room.close(pick)
        if not self.owed[pick]:
            return
        self.owed[pick] -= 1
        self.total_owed -= 1
        if not self.owed[pick]:
            self.owing.close(pick)
        if not kept and self.missing[pick]:
            self.missing[pick] -= 1
            self.total_missing -= 1
            if not self.missing[pick]:
                self.uncovered.close(pick)

    def _choose(self, row: int, drawn: int, u: np.ndarray) -> int:
        forced = self.total_owed >= self.remaining
        if self.total_owed and (forced or u[0] * self.remaining < self.total_missing):
            pick = self._started(self.uncovered, row, u[1])
            if pick is None and forced:
                pick = self._started(self.owing, row, u[1])
                pick = self._later(self.owing, row) if pick is None else pick
            if pick is not None:
                return pick
        if drawn >= 0 and self.count[drawn] < self.cap:
            return drawn
        pick = self._started(self.room, row, u[1])
        pick = self._later(self.room, row) if pick is None else pick
        if pick is None:
            self.unplaced += 1
            return max(drawn, 0)
        return pick

    def _started(self, pool: _Pool, row: int, u: float) -> int | None:
        """An open parent in force at ``row``'s moment, by weight; None when none is."""
        reach = int(self.timeline.reach[row])
        pick = pool.draw(reach, u)
        for attempt in range(1, 4 if self.ends else 1):
            if pick is None or self.timeline.takes(pick, row):
                break
            pick = pool.draw(reach, (u + attempt * 0.6180339887) % 1.0)
        if pick is not None and self.ends and not self.timeline.takes(pick, row):
            return None
        return pick

    def _later(self, pool: _Pool, row: int) -> int | None:
        """The earliest open parent that starts after ``row``'s moment, else the earliest open one."""
        pick = pool.first_open(int(self.timeline.reach[row]))
        return pick if pick is not None else pool.first_open(0)


class ForeignKeysMixin(SimulatorHost):
    """Parent selection for :class:`~misata.simulator.DataSimulator`."""

    _PERSON_TABLE_RE = re.compile(
        r"(customer|user|buyer|client|guest|member|account|patient|shopper|passenger)",
        re.I)

    def _eligibility_follows(self, table_name: str) -> dict[str, str]:
        """Columns that must be drawn after another, mapped to it.

        A relationship with ``parent_time`` and ``child_time`` draws each row's
        parent from those alive at the row's own time, so the key is generated
        after that time, or, when the time lives on another table
        (``child_time_table``), after the key that reaches it. A time derived
        from the parent itself (``relative_to``, ``inherits_curve_from``) needs
        the key first: a ``relative_to`` time comes after the key that reaches
        its parent, and an ``after_column`` time after its base. A column a
        ``first_child`` sets comes after the key, which chooses the rows it is
        set on.
        """
        params = {c.name: c.distribution_params or {}
                  for c in self.config.columns.get(table_name, [])}
        follows: dict[str, str] = {}
        for rel in self.config.relationships:
            if rel.child_table != table_name or not (rel.parent_time and rel.child_time):
                continue
            if rel.child_time_table:
                via = next((r for r in self.config.relationships
                            if r.child_table == table_name
                            and r.parent_table == rel.child_time_table), None)
                if via is not None and via.child_key != rel.child_key:
                    follows[rel.child_key] = via.child_key
            elif not any(k in params.get(rel.child_time, {})
                         for k in ("relative_to", "inherits_curve_from")):
                follows[rel.child_key] = rel.child_time
            for column in rel.first_child or {}:
                follows.setdefault(column, rel.child_key)
        for name, declared in params.items():
            parent = str(declared.get("relative_to") or "").partition(".")[0]
            key = next((r.child_key for r in self.config.relationships
                        if r.child_table == table_name and r.parent_table == parent), None)
            if declared.get("after_column"):
                follows.setdefault(name, str(declared["after_column"]))
            elif key is not None:
                follows.setdefault(name, key)
        return follows

    def _get_parent_ids(self, relationship: Relationship) -> np.ndarray:
        """
        Get valid parent IDs for foreign key generation, applying filters if defined.

        Args:
            relationship: Relationship definition

        Returns:
            Array of valid parent IDs
        """
        # Self-referential FK (e.g. employee.manager_id → employee):
        # the "parent" is the table being generated right now — sample PKs
        # from the batch that's already in context (or return empty so the
        # caller falls back to sequential IDs for root rows).
        if relationship.parent_table == relationship.child_table:
            if relationship.parent_table not in self.context:
                return np.array([])
            self_df = self.context[relationship.parent_table]
            if relationship.parent_key not in self_df.columns:
                return np.array([])
            return self_df[relationship.parent_key].dropna().values

        if relationship.parent_table not in self.context:
            return np.array([])

        # If _pk_store has the full parent PK array (not capped), use it for
        # unfiltered FK sampling — avoids child-distribution skew on large parents.
        if (
            not relationship.filters
            and relationship.parent_key == "id"
            and relationship.parent_table in self._pk_store
        ):
            return self._pk_store[relationship.parent_table]
        # The same for a key named anything else (orders.order_id), so a child
        # of a parent past MAX_CONTEXT_ROWS draws from every row, not the first.
        if not relationship.filters and (relationship.parent_table, relationship.parent_key) in self._key_store:
            return self._key_store[(relationship.parent_table, relationship.parent_key)]

        parent_df = self.context[relationship.parent_table]
        if relationship.parent_key not in parent_df.columns:
             return np.array([])

        if relationship.filters:
            mask = _parent_match(parent_df, relationship.filters,
                                 self._declared_columns(relationship.parent_table))
            return parent_df.loc[mask, relationship.parent_key].values
        return parent_df[relationship.parent_key].values

    @staticmethod
    def _relationship_key(relationship: Any) -> tuple[str, str, str, str]:
        return (relationship.parent_table, relationship.parent_key,
                relationship.child_table, relationship.child_key)

    def _record_coverage(self, table_name: str, df: pd.DataFrame, *, append: bool) -> None:
        """Record which parents in ``df`` a conditional ``min_children`` owes children.

        A parent is owed them when it matches the relationship's ``filters``
        (the parents a child may point at) and its ``min_children_when``.
        ``append`` adds one batch to what earlier batches recorded; otherwise
        ``df`` is the whole table and replaces it.
        """
        for rel in self.config.relationships:
            if (rel.parent_table != table_name or rel.child_table == table_name
                    or not rel.min_children_when or rel.parent_key not in df.columns):
                continue
            declared = self._declared_columns(table_name)
            mask = (_parent_match(df, rel.filters or {}, declared)
                    & _parent_match(df, rel.min_children_when, declared))
            ids = df.loc[mask, rel.parent_key].dropna().to_numpy()
            key = self._relationship_key(rel)
            kept = self._coverage_store.get(key) if append else None
            self._coverage_store[key] = ids if kept is None else np.concatenate([kept, ids])

    def _child_effective_time(
        self,
        relationship: Any,
        table_data: Optional[pd.DataFrame],
    ) -> Optional[pd.Series]:
        """The moment a child row happened, for eligibility purposes.

        Usually a column on the child itself. But the moment that matters is
        not always the child's own: an order line has no date, it inherits its
        order's. ``child_time_table`` names the table that owns the moment, and
        it is reached through the child's existing foreign key to that table,
        which by topological ordering is already populated.
        """
        if table_data is None:
            return None
        col = relationship.child_time
        if not relationship.child_time_table:
            if col not in table_data.columns:
                return None
            moments = table_data[col]
            if pd.api.types.is_datetime64_any_dtype(moments):
                return moments
            return pd.to_datetime(moments, errors="coerce", cache=False)

        via = next(
            (r for r in self.config.relationships
             if r.child_table == relationship.child_table
             and r.parent_table == relationship.child_time_table),
            None,
        )
        owner = self.context.get(relationship.child_time_table)
        if via is None or owner is None:
            return None
        if via.child_key not in table_data.columns:
            return None
        if col not in owner.columns or via.parent_key not in owner.columns:
            return None
        lookup = pd.Series(
            pd.to_datetime(owner[col], errors="coerce").values,
            index=owner[via.parent_key].values,
        )
        lookup = lookup[~lookup.index.duplicated(keep="first")]
        return pd.to_datetime(
            table_data[via.child_key].map(lookup), errors="coerce")

    def _temporal_eligible_fk(
        self,
        relationship: Any,
        table_data: Optional[pd.DataFrame],
        parent_ids: np.ndarray,
        size: int,
        popularity: Optional[np.ndarray] = None,
    ) -> Optional[Tuple[np.ndarray, "_Eligibility"]]:
        """Draw each foreign key only from parents that already existed.

        A row cannot reference something that did not exist when it happened.
        Every generator gets this wrong by construction, because a foreign key
        is drawn from the whole parent table without asking when the parent was
        born, and the result is order lines containing products invented months
        after the order was placed.

        The parents are sorted once by birth time; ``searchsorted`` then gives,
        per child row, how many parents were alive at that moment, and the draw
        is over that prefix, weighted by ``popularity`` (aligned to
        ``parent_ids``) so the parents in force keep the fan-out skew an
        unconstrained draw has, or uniform without it. One sort and one binary
        search for the whole column, so the guarantee costs O(n log n) rather
        than a per-row filter. With ``parent_end`` the draw is over the parents
        in force at the row's moment instead (see :meth:`_draw_in_force`).

        Returns ``(values, eligibility)`` or ``None`` to fall through to
        ordinary sampling when the declaration is absent or the columns it
        names are not available yet.
        """
        if not relationship.parent_time or not relationship.child_time:
            return None
        parent_ctx = self.context.get(relationship.parent_table)
        if parent_ctx is None or relationship.parent_time not in parent_ctx.columns:
            return None
        if relationship.parent_key not in parent_ctx.columns:
            return None

        child_time = self._child_effective_time(relationship, table_data)
        if child_time is None or len(child_time) != size:
            return None

        spans = self._parent_spans(relationship, parent_ctx, parent_ids)
        if spans is None:
            return None
        ids_sorted, birth_sorted = spans.ids, spans.births
        weights = (None if popularity is None
                   else np.asarray(popularity, float)[spans.known][spans.order])

        child_ns = child_time.values.astype("datetime64[ns]").astype("int64")
        # A child with no known time is unconstrained: any parent will do.
        undated = child_time.isna().values
        child_ns = np.where(undated, birth_sorted[-1], child_ns)

        alive = np.searchsorted(birth_sorted, child_ns, side="right")
        orphaned = alive == 0
        # A bounded relationship's rows are settled along the timeline, and
        # containment moves a row that precedes its parent into the
        # parent's span, so none is left in breach.
        if orphaned.any() and relationship.max_children is None:
            first = pd.Timestamp(birth_sorted[0]).date()
            warn(
                f"Temporal eligibility {relationship.parent_table}->"
                f"{relationship.child_table}.{relationship.child_key}: "
                f"{int(orphaned.sum())} of {size} rows happened before the "
                f"first {relationship.parent_table} row existed "
                f"({relationship.parent_time} starts {first}); they reference "
                f"the earliest parent, which violates the declaration. Move "
                f"{relationship.parent_table}.{relationship.parent_time} "
                f"earlier, or start {relationship.child_table} later.",
                ConformanceWarning,
            )
        alive = np.maximum(alive, 1)

        cumulative = None if weights is None else np.cumsum(weights)
        draw = _prefix_draw(self.rng.random(size), alive, cumulative)
        if spans.ends is not None:
            draw = self._draw_in_force(draw, alive, spans.ends, child_ns, undated, cumulative)
        values = ids_sorted[draw]
        return values, (spans.birth_of, child_ns, spans.end_of)

    def _parent_spans(self, relationship: Any, parent_ctx: pd.DataFrame,
                      parent_ids: np.ndarray) -> Optional[_ParentSpans]:
        """The candidate parents' spans sorted by start, or None when none has a start.

        Computed once per relationship and reused while the parent's context
        and the candidates are unchanged, which is every batch once the
        parent table is complete.
        """
        rel_key = self._relationship_key(relationship)
        cached = self._span_cache.get(rel_key)
        if cached is not None and cached.serves(parent_ctx, parent_ids):
            return cached
        index, born = _first_ns(parent_ctx[relationship.parent_key].values,
                                pd.to_datetime(parent_ctx[relationship.parent_time],
                                               errors="coerce"))
        ids = np.asarray(parent_ids)
        birth = _ns_of(ids, index, born)
        known = birth != _NAT
        if not known.any():
            return None
        order = np.argsort(birth[known], kind="stable")
        ids_sorted, birth_sorted = ids[known][order], birth[known][order]
        end_sorted = self._parent_end_ns(relationship, parent_ctx, ids_sorted)
        spans = _ParentSpans(
            context=parent_ctx, parent_ids=parent_ids, known=known, order=order,
            ids=ids_sorted, births=birth_sorted, ends=end_sorted,
            birth_of={pid: int(b) for pid, b in zip(ids_sorted, birth_sorted, strict=True)},
            end_of=_end_map(ids_sorted, end_sorted))
        self._span_cache[rel_key] = spans
        return spans

    def _draw_in_partition(self, ids: np.ndarray, births: np.ndarray | None,
                           ends: np.ndarray | None, child_ns: np.ndarray | None,
                           size: int) -> np.ndarray:
        """Parents for ``size`` rows of one partition, alive at each row's moment when dated."""
        if births is None or child_ns is None:
            draw = np.minimum((self.rng.random(size) * ids.size).astype("int64"), ids.size - 1)
            return ids[draw]
        order = np.argsort(births, kind="stable")
        alive = np.maximum(np.searchsorted(births[order], child_ns, side="right"), 1)
        draw = np.minimum((self.rng.random(size) * alive).astype("int64"), alive - 1)
        if ends is not None:
            draw = self._draw_in_force(draw, alive, ends[order], child_ns,
                                       child_ns == _UNDATED)
        return ids[order][draw]

    def _parent_end_ns(self, relationship: Any, parent_ctx: pd.DataFrame,
                       ids: np.ndarray) -> np.ndarray | None:
        """Each parent's last covered instant in ns, aligned to ``ids``, or None.

        A ``date`` end covers the whole of its day, the rule containment
        applies; a parent with no end is in force from its start onwards.
        """
        end_col = relationship.parent_end
        if not end_col or end_col not in parent_ctx.columns:
            return None
        index, ended = _first_ns(parent_ctx[relationship.parent_key].values,
                                 pd.to_datetime(parent_ctx[end_col], errors="coerce"))
        end_ns = _ns_of(np.asarray(ids), index, ended)
        open_ended = end_ns == _NAT
        end_ns = np.where(open_ended, 0, end_ns)
        if end_is_whole_day(self.config, relationship):
            end_ns = end_ns + (NS_PER_DAY - 1)
        return np.where(open_ended, _UNDATED, end_ns)

    def _draw_in_force(self, draw: np.ndarray, alive: np.ndarray, end_sorted: np.ndarray,
                       child_ns: np.ndarray, undated: np.ndarray,
                       cumulative: Optional[np.ndarray] = None) -> np.ndarray:
        """Redraw each row whose parent had lapsed by the row's moment.

        ``draw`` indexes parents sorted by birth, drawn over the ``alive``
        prefix (weighted by the running sum ``cumulative`` when given); a draw
        whose parent ended before the row is redrawn from the same prefix the
        same way until it lands on a parent in force, so the result is drawn
        over the parents in force alone. A row with no parent in force at
        its moment keeps its draw among the parents born by then, and
        containment then places its time inside that parent's span.
        """
        in_force_exists = np.maximum.accumulate(end_sorted)[alive - 1] >= child_ns
        lapsed = (end_sorted[draw] < child_ns) & ~undated & in_force_exists
        for _ in range(32):
            rows = np.flatnonzero(lapsed)
            if not rows.size:
                return draw
            redraw = _prefix_draw(self.rng.random(rows.size), alive[rows], cumulative)
            draw[rows] = redraw
            lapsed[rows] = end_sorted[redraw] < child_ns[rows]
        weights = None if cumulative is None else np.diff(cumulative, prepend=0.0)
        for row in np.flatnonzero(lapsed):
            in_force = np.flatnonzero(end_sorted[:alive[row]] >= child_ns[row])
            within = None if weights is None else np.cumsum(weights[in_force])
            pick = _prefix_draw(np.array([self.rng.random()]),
                                np.array([in_force.size]), within)
            draw[row] = in_force[pick[0]]
        return draw

    def _partitioned_fk(
        self,
        relationship: Any,
        table_data: Optional[pd.DataFrame],
        parent_ids: np.ndarray,
        size: int,
    ) -> Optional[Tuple[np.ndarray, Optional[_Eligibility],
                        Tuple[Dict[Any, Any], np.ndarray]]]:
        """Draw each key from parents inside the child's own partition.

        Multi-tenancy is the case that matters: a task must belong to a project
        in its own tenant, and an ordinary foreign key drawn from the whole
        parent table crosses that line about (1 - 1/tenants) of the time. The
        Warren suite measured it at 2,494 of 3,000 rows.

        Partitions are usually few (tenants, regions), so the loop is over
        partitions and every row inside one is handled vectorised. That also
        makes composing with temporal eligibility straightforward: inside a
        partition, the same births-sorted binary search applies.

        Returns ``(values, eligibility_or_None)``, or ``None`` to fall through
        when the declaration is absent or its columns are not available yet.
        """
        cols = list(getattr(relationship, "partition_by", None) or [])
        if not cols or table_data is None:
            return None
        parent_ctx = self.context.get(relationship.parent_table)
        if parent_ctx is None or relationship.parent_key not in parent_ctx.columns:
            return None
        if any(c not in parent_ctx.columns for c in cols):
            return None
        if any(c not in table_data.columns for c in cols):
            return None

        allowed = pd.Index(np.asarray(parent_ids))
        pdf = parent_ctx[parent_ctx[relationship.parent_key].isin(allowed)]
        if pdf.empty:
            return None

        # One factorisation across both sides so the codes are comparable.
        if len(cols) == 1:
            p_key = pd.Index(pdf[cols[0]])
            c_key = pd.Index(table_data[cols[0]])
        else:
            p_key = pd.MultiIndex.from_frame(pdf[cols])
            c_key = pd.MultiIndex.from_frame(table_data[cols])
        codes, _ = pd.factorize(p_key.append(c_key))
        p_codes, c_codes = codes[: len(p_key)], codes[len(p_key):]
        p_pids = pdf[relationship.parent_key].to_numpy()

        # Temporal eligibility, if this relationship also declares it, applies
        # within the partition rather than instead of it.
        births = None
        child_ns = None
        ends = self._parent_end_ns(relationship, pdf, p_pids)
        ptime = getattr(relationship, "parent_time", None)
        if ptime and getattr(relationship, "child_time", None):
            if ptime in pdf.columns:
                ct = self._child_effective_time(relationship, table_data)
                if ct is not None and len(ct) == size:
                    births = pd.to_datetime(
                        pdf[ptime], errors="coerce"
                    ).to_numpy(dtype="datetime64[ns]").astype("int64")
                    child_ns = ct.to_numpy(dtype="datetime64[ns]").astype("int64")
                    undated = ct.isna().to_numpy()
                    child_ns = np.where(undated, _UNDATED, child_ns)

        values = np.empty(size, dtype=p_pids.dtype)
        stranded = 0
        for code in np.unique(c_codes):
            rows = np.flatnonzero(c_codes == code)
            in_part = np.flatnonzero(p_codes == code)
            if in_part.size == 0:
                # No parent shares this child's partition. Falling back to a
                # cross-partition parent would be the very leak this prevents,
                # so these rows keep an arbitrary in-partition-less parent and
                # the warning names the fix.
                stranded += rows.size
                values[rows] = p_pids[0]
                continue
            values[rows] = self._draw_in_partition(
                p_pids[in_part], None if births is None else births[in_part],
                None if ends is None else ends[in_part],
                None if child_ns is None else child_ns[rows], rows.size)

        if stranded:
            warn(
                f"Partitioned foreign key {relationship.parent_table}->"
                f"{relationship.child_table}.{relationship.child_key}: "
                f"{stranded} of {size} rows are in a partition "
                f"({', '.join(cols)}) that has no {relationship.parent_table} "
                f"row at all, so they cannot stay inside it. Give every "
                f"partition at least one {relationship.parent_table} row, or "
                f"raise {relationship.parent_table}.row_count.",
                ConformanceWarning,
            )

        eligibility = None
        if births is not None:
            eligibility = ({pid: int(b) for pid, b in zip(p_pids, births, strict=True)},
                           child_ns, _end_map(p_pids, ends))
        partition = ({pid: int(code) for pid, code in zip(p_pids, p_codes, strict=True)},
                     c_codes)
        return values, eligibility, partition

    def _fk_popularity_weights(
        self,
        relationship: Relationship,
        parent_ids: np.ndarray,
        sampling: str,
        params: Dict[str, Any],
    ) -> np.ndarray:
        """A fixed popularity weight per parent, keyed by the parent's ID.

        Real fan-out is concentrated: a few customers place most orders and a
        few products take most sales. Uniform assignment gives every parent
        about the same number of children, one of the clearest tells of
        generated data. Each parent's weight comes from a hash of its ID (and
        the seed), so it is the same in every batch and under any filter on
        the parent set, and it draws nothing from the main RNG stream.

        ``auto`` (default) is lognormal with ``popularity_sigma`` (1.1 gives a
        children-per-parent Gini near 0.55). ``pareto`` keeps its documented
        ``alpha`` shape.
        """
        ids = np.asarray(parent_ids)
        cache = self.__dict__.setdefault("_fk_weight_cache", {})
        ckey = (relationship.parent_table, relationship.parent_key, sampling,
                params.get("alpha"), params.get("popularity_sigma"))
        hit = cache.get(ckey)
        if hit is not None and len(hit[0]) == len(ids) and np.array_equal(hit[0], ids):
            return hit[1]
        key = (f"{self.config.seed or 0}:{relationship.parent_table}."
               f"{relationship.parent_key}")
        hash_key = f"{zlib.crc32(key.encode()):016d}"[:16]
        h = pd.util.hash_array(ids.astype(str) if ids.dtype == object else ids,
                               hash_key=hash_key)
        u = (h >> np.uint64(11)).astype(np.float64) / float(1 << 53)
        u = np.clip(u, 1e-12, 1 - 1e-12)
        if sampling == "pareto":
            alpha = max(float(params.get("alpha", 1.5)), 0.1)
            weights = np.power(1.0 - u, -1.0 / alpha)
        else:
            from scipy.special import ndtri
            sigma = max(float(params.get(
                "popularity_sigma",
                self._default_popularity_sigma(relationship.parent_table))), 0.0)
            weights = np.exp(sigma * ndtri(u))
        cache[ckey] = (ids, weights)
        return weights

    @staticmethod
    def _first_child_unplaced(relationship: Any, table_name: str) -> MisataError:
        """The error for a ``first_child`` its key could not place by temporal eligibility."""
        return MisataError(
            f"first_child on {relationship.parent_table} -> {table_name} could not be placed: "
            f"{table_name}.{relationship.child_key} is placed by temporal eligibility, which "
            f"needs {relationship.parent_table}.{relationship.parent_time} and "
            f"{table_name}.{relationship.child_time} generated before the key and a "
            f"non-unique key")

    def _place_first_children(self, table_name: str, relationship: Any, values: np.ndarray,
                              eligibility: Optional["_Eligibility"]) -> np.ndarray:
        """Give each parent seen for the first time its ``first_child``.

        Of a parent's rows in this batch, the one earliest in time (then in
        position) becomes its first child: it moves to the parent's own time,
        which temporal eligibility puts at or before every other child, and
        holds the declared values once their columns are drawn. A date child
        takes the parent's day; feasibility refuses one under a datetime
        parent, whose day starts before the parent does. Parents met
        in an earlier batch already have theirs. Returns ``values`` unchanged.
        """
        first = relationship.first_child
        if not first or len(values) == 0:
            return values
        if eligibility is None:
            raise self._first_child_unplaced(relationship, table_name)
        from misata.feasibility import (
            first_child_time_problem,
            first_child_value_problem,
            first_child_values,
        )
        rel_key = self._relationship_key(relationship)
        if rel_key not in self._first_child_parents:
            time_problem = first_child_time_problem(self.config, relationship)
            if time_problem:
                raise MisataError(f"first_child on {relationship.parent_table} -> "
                                  f"{table_name} cannot be placed: {time_problem}")
            for name, value in first.items():
                reason = first_child_value_problem(self.config, table_name, name, value)
                if reason:
                    raise MisataError(f"first_child on {relationship.parent_table} -> "
                                      f"{table_name} cannot hold {name}={value!r}: {reason}")
        births, child_ns, _ends = eligibility
        given = self._first_child_parents.setdefault(rel_key, set())
        order = np.lexsort((np.arange(len(values)), child_ns))
        keys = pd.Series(np.asarray(values, dtype=object)[order])
        earliest = order[~keys.duplicated().to_numpy()]
        rows = np.sort(np.array([row for row in earliest if values[row] not in given
                                 and values[row] in births], dtype=np.int64))
        if not len(rows):
            return values
        given.update(values[row] for row in rows)
        when = pd.to_datetime(np.array([births[values[row]] for row in rows], dtype=np.int64))
        time_column = next((c for c in self.config.get_columns(table_name)
                            if c.name == relationship.child_time), None)
        if time_column is not None and time_column.type == "date":
            when = when.normalize()
        self._batch_pins[table_name] = _Pins(
            rows=rows, values={relationship.child_time: when.to_numpy(),
                               **first_child_values(self.config, relationship)})
        return values

    def _settle_children(
        self,
        values: np.ndarray,
        parent_ids: np.ndarray,
        relationship: Any,
        popularity: Optional[np.ndarray] = None,
        eligibility: Optional["_Eligibility"] = None,
        partition: Optional[Tuple[Dict[Any, Any], np.ndarray]] = None,
    ) -> np.ndarray:
        """Hold the relationship's children-per-parent bounds on a batch of child keys.

        Under temporal eligibility a ``max_children`` bound and the minimum
        are settled together along the rows' timeline (see
        :meth:`_settle_in_time`). Otherwise ``max_children`` moves surplus
        rows first and ``min_children`` then covers parents short of their
        minimum from parents above it, which never lifts a parent past the
        maximum because the minimum is below it. The final counts are
        recorded so later batches see them.
        """
        cap = getattr(relationship, "max_children", None)
        if cap is not None and eligibility is not None:
            values = self._settle_in_time(values, parent_ids, relationship, popularity,
                                          eligibility)
        else:
            values = self._ensure_max_children(values, parent_ids, relationship, popularity)
            values = self._ensure_min_children(values, parent_ids, relationship,
                                               eligibility=eligibility, partition=partition)
        if cap is not None:
            from collections import Counter
            state = self.__dict__.setdefault("_max_children_state", {})
            state.setdefault(self._relationship_key(relationship), Counter()).update(
                np.asarray(values).tolist())
        return values

    def _ensure_max_children(
        self,
        values: np.ndarray,
        parent_ids: np.ndarray,
        relationship: Any,
        popularity: Optional[np.ndarray] = None,
    ) -> np.ndarray:
        """Move every row past a parent's ``max_children`` to a parent with room.

        A parent's count is its rows in earlier batches plus this one. Its
        rows in batch order are kept up to the bound and the rest are
        surplus. Each surplus row goes to a parent below the bound, drawn
        with the relationship's popularity weights from the seeded stream, so
        the skew of the draw survives under the cap. Without a declared
        bound the keys are returned untouched and nothing is drawn.
        """
        cap = getattr(relationship, "max_children", None)
        if cap is None or len(values) == 0:
            return values
        values = np.asarray(values).copy()
        seen = self.__dict__.get("_max_children_state", {}).get(
            self._relationship_key(relationship), {})
        codes, uniques = pd.factorize(values)
        prior = np.array([seen.get(pid, 0) for pid in uniques], dtype=np.int64)
        rank = pd.Series(codes).groupby(codes).cumcount().to_numpy()
        surplus = np.flatnonzero(prior[codes] + rank >= cap)
        if not len(surplus):
            return values
        ids = np.asarray(parent_ids)
        kept = pd.Series(np.delete(values, surplus)).value_counts()
        held = np.array([seen.get(pid, 0) for pid in ids], dtype=np.int64) + \
            kept.reindex(ids, fill_value=0).to_numpy(dtype=np.int64)
        room = np.maximum(cap - held, 0)
        weights = (np.ones(len(ids)) if popularity is None
                   else np.asarray(popularity, dtype=float))
        if self._place_surplus(values, surplus, ids, room, weights):
            raise MisataError(
                f"max_children={cap} on {relationship.parent_table}->"
                f"{relationship.child_table}: {relationship.child_table} has more rows than "
                f"its parents have room for; raise max_children or lower "
                f"{relationship.child_table}'s row count")
        return values

    def _place_surplus(self, values: np.ndarray, surplus: np.ndarray, ids: np.ndarray,
                       room: np.ndarray, weights: np.ndarray) -> int:
        """Point the ``surplus`` rows of ``values`` at parents with ``room``, in place.

        Each round draws one candidate per pending row, with probability in
        proportion to its weight among the parents with room, and accepts a
        candidate's first rows up to its room. Returns how many rows found
        no parent with room.
        """
        pending = surplus
        while len(pending):
            open_ = np.flatnonzero(room > 0)
            if not len(open_):
                return len(pending)
            p = weights[open_] / weights[open_].sum()
            picks = open_[self.rng.choice(len(open_), size=len(pending), p=p)]
            rank = pd.Series(picks).groupby(picks).cumcount().to_numpy()
            taken = rank < room[picks]
            values[pending[taken]] = ids[picks[taken]]
            np.subtract.at(room, picks[taken], 1)
            pending = pending[~taken]
        return 0

    def _settle_in_time(self, values: np.ndarray, parent_ids: np.ndarray, relationship: Any,
                        popularity: np.ndarray | None,
                        eligibility: _Eligibility) -> np.ndarray:
        """Hold ``max_children`` and ``min_children`` together under temporal eligibility.

        A row may reference only the parents that started by its moment, so
        the parents a row can take grow with time. The rows are settled in
        ascending moment: a row keeps the parent it drew while that parent
        has room, and otherwise draws again, by popularity, among the
        started parents with room. Every earlier row went to a parent that a
        later row may also take, so which of them it took never narrows what
        a later row can reach, and the bound fails only when the moments
        leave too few started parents. Parents short of their minimum take a
        row with probability equal to their total shortfall over the rows
        still to come, and every row once the two are equal; a parent that
        started by the row's moment is preferred. That spreads coverage over
        the timeline and covers every parent whenever the moments allow it.

        When the moments do not allow it, a row goes to the earliest parent
        that started after it and still has room (or is still short), and
        containment then moves the row's time into that parent's span, so
        both bounds and eligibility hold on the written rows. Nothing is
        drawn when the draw already holds both bounds.
        """
        cap = int(relationship.max_children)
        low = self._coverage_minimum(relationship, len(parent_ids), len(values))
        timeline = _Timeline.of(np.asarray(parent_ids), eligibility, popularity)
        rel_key = self._relationship_key(relationship)
        seen = self.__dict__.get("_max_children_state", {}).get(rel_key, {})
        held = np.array([seen.get(pid, 0) for pid in timeline.ids], dtype=np.int64)
        owed = np.zeros(len(held), dtype=np.int64)
        if low > 0:
            covered = self._covered_parents(relationship, np.asarray(parent_ids))
            owed = np.where(np.isin(timeline.ids, covered), np.maximum(low - held, 0), 0)
        drawn = timeline.positions(values)
        taken = np.bincount(drawn[drawn >= 0], minlength=len(held))
        if (drawn >= 0).all() and (held + taken <= cap).all() \
                and not np.maximum(owed - taken, 0).any():
            return values
        table = self.config.get_table(relationship.child_table)
        planned = (self._planned_row_count(relationship.child_table, table.row_count)
                   if table is not None else len(values))
        remaining = max(planned - int(sum(seen.values())), len(values))
        settled = _Settlement(timeline, held, owed, drawn, cap, remaining)
        picks = settled.run(drawn, self.rng.random((len(values), 2)))
        if settled.unplaced:
            raise MisataError(
                f"max_children={cap} on {relationship.parent_table}->"
                f"{relationship.child_table}: {settled.unplaced} row(s) of "
                f"{relationship.child_table} have no parent below the bound; raise "
                f"max_children or lower {relationship.child_table}'s row count")
        return timeline.ids[picks]

    def _ensure_min_children(
        self,
        values: np.ndarray,
        parent_ids: np.ndarray,
        relationship: Any,
        eligibility: Optional["_Eligibility"] = None,
        partition: Optional[Tuple[Dict[Any, Any], np.ndarray]] = None,
    ) -> np.ndarray:
        """Guarantee every eligible parent at least ``min_children`` child rows.

        An order with zero line items does not exist in real data, and a
        zero-item order poisons everything downstream of it: its rolled-up
        total is 0, so payments clamped against it collapse to 0 too. Rows are
        reassigned only from parents holding MORE than the minimum, so no
        covered parent is ever pushed back under it. When the child table is
        simply too small to cover the parents, the shortfall warns — a partial
        cover with a loud message beats silently inventing rows.

        With ``min_children_when`` only the parents matching it are owed
        children (see :meth:`_covered_parents`). Every other parent is owed
        nothing, so it may give up rows down to none; the popularity weighting
        that drew the keys still shapes the children those parents keep.

        ``eligibility`` carries temporal eligibility as (parent birth in ns,
        child time in ns, parent end in ns for parents that end). When present,
        a row is only donated to a parent in force at that row's moment, so
        coverage can never manufacture the very violation
        :meth:`_temporal_eligible_fk` just removed. A parent
        born after every child row is genuinely uncoverable, and that is a fact
        about the declarations rather than a failure of the search.

        ``partition`` does the same job for partition isolation as (parent
        partition per id, child partition per row). Coverage that reassigned a
        row to a parent in another tenant would re-open the leak
        :meth:`_partitioned_fk` just closed, so a parent is only ever covered
        from inside its own partition.
        """
        min_children = self._coverage_minimum(relationship, len(parent_ids), len(values))
        if min_children <= 0 or len(values) == 0:
            return values
        covered = self._covered_parents(relationship, parent_ids)
        if len(covered) == 0:
            return values

        from collections import Counter
        values = np.asarray(values).copy()
        # Coverage accumulates across batches. Counting one batch at a time,
        # every 10k-row batch tried to cover every parent from scratch and
        # always started with the same first parents, so a child table larger
        # than one batch left most parents uncovered (and warned each batch).
        rel_key = self._relationship_key(relationship)
        state = self.__dict__.setdefault("_min_children_state", {})
        seen, rows_so_far, warned, carried = state.get(rel_key, (Counter(), 0, False, []))
        # A parent's count is its earlier batches plus this one, looked up per
        # parent rather than merged, so a batch costs time in its own size.
        batch = Counter(values.tolist())

        def count(pid: Any) -> int:
            return int(seen.get(pid, 0)) + int(batch.get(pid, 0))

        table = self.config.get_table(relationship.child_table)
        planned = (self._planned_row_count(relationship.child_table, table.row_count)
                   if table is not None else len(values))
        last_batch = rows_so_far + len(values) >= planned
        if not warned and min_children * len(covered) > planned:
            from misata.intervals import owed_window
            in_force = owed_window(self.config, relationship) is not None
            if in_force or (self.strict and covered is not parent_ids):
                self._refuse_conditional_capacity(relationship, min_children, len(covered),
                                                  planned, in_force=in_force)
            warn(
                f"Relationship {relationship.parent_table}->{relationship.child_table}: "
                f"min_children={min_children} needs at least "
                f"{min_children * len(covered)} child rows but only "
                f"{planned} exist; covering as many parents as possible.",
                ConformanceWarning,
            )
            warned = True
        # Each batch owes the parents in proportion to its share of the rows,
        # plus any an earlier batch could not reach. Owing every uncovered
        # parent at once would steal whole batches until all were covered, then
        # let the popular parents pile up unchecked.
        owed: Iterable[Any] = covered
        if planned > len(values):
            n = len(covered)
            lo = rows_so_far * n // planned
            hi = n if last_batch else (rows_so_far + len(values)) * n // planned
            owed = list(dict.fromkeys(list(carried) + list(covered[lo:hi])))
        needed: list = []
        for pid in owed:
            short = min_children - count(pid)
            if short > 0:
                needed.extend([pid] * short)
        if not needed:
            seen.update(values.tolist())
            state[rel_key] = (seen, rows_so_far + len(values), warned, [])
            return values
        if eligibility is not None:
            needed = _reachable_first(needed, eligibility)
        owed_all = needed
        needed = needed[: len(values)]

        if covered is parent_ids:
            def floor(donor: Any) -> int:
                return min_children
        else:
            owing = set(covered.tolist())

            def floor(donor: Any) -> int:
                return min_children if donor in owing else 0

        unplaced = self._reassign_rows(values, needed, batch, count, floor, eligibility, partition)
        seen.update(values.tolist())
        carried = list(dict.fromkeys(unplaced + owed_all[len(needed):]))
        state[rel_key] = (seen, rows_so_far + len(values), warned, carried)
        if last_batch and not warned:
            remaining = sum(1 for pid in covered if seen.get(pid, 0) < min_children)
            if remaining:
                warn(
                    f"Relationship {relationship.parent_table}->{relationship.child_table}: "
                    f"{remaining} parent(s) remain under min_children="
                    f"{min_children}; the child table cannot cover them without "
                    "starving other parents.",
                    ConformanceWarning,
                )
        return values

    @staticmethod
    def _refuse_conditional_capacity(relationship: Any, min_children: int, owed: int,
                                     planned: int, *, in_force: bool = False) -> None:
        """Refuse a ``min_children`` the generated parents put out of reach.

        Which parents match ``min_children_when``, and which are in force
        over the child time's window under containment, is known only once
        the parent table exists, so this is the check feasibility can only
        estimate: the realised count of parents owed children against the
        child table's rows.
        """
        from misata.feasibility import Conflict, InfeasibleSchema

        needed = min_children * owed
        link = f"{relationship.parent_table}→{relationship.child_table}"
        owing = []
        if relationship.min_children_when:
            owing.append("match min_children_when")
        if in_force:
            owing.append(f"are in force over {relationship.child_table}."
                         f"{relationship.child_time}'s window")
        condition = (" with min_children_when" if relationship.min_children_when else "") + \
            (f" under containment in {relationship.parent_end}" if in_force else "")
        raise InfeasibleSchema([Conflict(
            kind="min_children_exceeds_capacity",
            where=f"{relationship.child_table}.{relationship.child_key}",
            declarations=[f"min_children={min_children}{condition} on {link}",
                          f"row_count on {relationship.child_table}"],
            arithmetic=(f"{owed} generated {relationship.parent_table} rows "
                        f"{' and '.join(owing)} × {min_children} children = {needed} rows "
                        f"needed, but {relationship.child_table} has only {planned}"),
            remedy=(f"raise {relationship.child_table}.row_count to at least {needed} with a "
                    f"margin for the draw, lower min_children, or narrow the parents owed"),
        )])

    def _coverage_minimum(self, relationship: Any, parents: int, rows: int) -> int:
        """The children each covered parent is owed: the declared ``min_children``.

        A key that partitions a relationship below it (orgs.tenant_id
        partitions users -> orgs) owes one child per parent even undeclared,
        because a tenant with no org strands its users outside any org of
        their own and popularity weighting makes that likely. It is applied
        only when the child table has rows enough to cover every parent.
        """
        min_children = int(getattr(relationship, "min_children", 0) or 0)
        if min_children <= 0 and self._partitions_downstream(relationship):
            table = self.config.get_table(relationship.child_table)
            planned = (self._planned_row_count(relationship.child_table, table.row_count)
                       if table is not None else rows)
            if planned >= parents:
                min_children = 1
        return min_children

    def _covered_parents(self, relationship: Any, parent_ids: np.ndarray) -> np.ndarray:
        """The parents ``min_children`` is held for, in generation order.

        Every candidate parent, unless the relationship declares
        ``min_children_when`` with a positive ``min_children``: then only the
        parents matching both it and ``filters``, recorded whole as the parent
        table was generated. Under containment only the parents in force at
        some moment of the child time's declared window are owed children
        (see :func:`misata.intervals.owed_parents`).
        """
        covered = parent_ids
        if getattr(relationship, "min_children_when", None) and \
                int(getattr(relationship, "min_children", 0) or 0) > 0:
            covered = self._coverage_store.get(self._relationship_key(relationship),
                                               np.array([], dtype=object))
        parents = self.context.get(relationship.parent_table)
        if parents is None or relationship.parent_key not in parents.columns:
            return covered
        rel_key = self._relationship_key(relationship)
        cached = self._owed_cache.get(rel_key)
        if cached is not None and cached[0] is parents and cached[1] is covered:
            return cached[2]
        from misata.intervals import owed_parents
        owed = owed_parents(self.config, relationship, parents)
        result = covered if owed is None or owed.all() else covered[
            np.isin(covered, parents.loc[owed, relationship.parent_key].to_numpy())]
        self._owed_cache[rel_key] = (parents, covered, result)
        return result

    def _reassign_rows(self, values: np.ndarray, needed: list, batch: Any,
                       count: Callable[[Any], int], floor: Callable[[Any], int],
                       eligibility: _Eligibility | None,
                       partition: tuple[dict[Any, Any], np.ndarray] | None) -> list:
        """Point rows of ``values`` at the ``needed`` parents, in place; return those left owed.

        A row is taken only from a parent holding more than ``floor`` of it,
        so no parent drops under what it is owed, and given only to a parent
        in force at the row's moment (``eligibility``) and sharing its
        partition (``partition``). Rows are visited in a seeded random order
        and offered to the parents in queue order. A parent few rows can take
        holds the head of the queue until one comes, so the rows visited
        before it are offered to no one else; each parent still owed after
        that pass takes the first row, in the same order, that it may take
        and whose parent can spare it. The returned parents keep their queue
        order; none of them can take any row of ``values``.
        """
        positions = self.rng.permutation(len(values))
        ni = 0
        for pos in positions:
            if ni >= len(needed):
                break
            donor = values[pos]
            if count(donor) <= floor(donor):
                continue
            if eligibility is not None and not _in_force(eligibility, needed[ni], pos):
                continue          # that parent did not exist yet, or had ended, at this row
            if partition is not None:
                parent_part, child_part = partition
                want = parent_part.get(needed[ni], _MISSING)
                if want is not _MISSING and child_part[pos] != want:
                    continue      # that parent lives in another partition
            batch[donor] -= 1
            values[pos] = needed[ni]
            batch[needed[ni]] += 1
            ni += 1
        return _place_on_donors(values, needed[ni:], positions, batch, count, floor,
                                eligibility, partition)

    def _partitions_downstream(self, relationship: Any) -> bool:
        """True when this relationship's child key is a ``partition_by``
        column of a relationship whose parent is this child table."""
        for rel in self.config.relationships:
            if (rel.parent_table == relationship.child_table
                    and relationship.child_key in (getattr(rel, "partition_by", None) or [])):
                return True
        return False

    def _unique_fk(self, table_name: str, column_name: str, relationship: Any,
                   parent_ids: np.ndarray, size: int) -> np.ndarray:
        """Parent keys for a unique foreign key, never repeating across batches."""
        key = (table_name, column_name)
        used = self._unique_fk_used.get(key)
        available = parent_ids if used is None else parent_ids[~np.isin(parent_ids, used)]
        if size > len(available):
            raise ValueError(
                f"{table_name}.{column_name} is unique and references "
                f"{relationship.parent_table}.{relationship.parent_key}, so it can "
                f"hold at most one row per parent: {len(available):,} unused parents, "
                f"{size:,} rows requested. Lower {table_name}'s row count to "
                f"{len(parent_ids):,} or fewer."
            )
        chosen = self.rng.choice(available, size=size, replace=False)
        self._unique_fk_used[key] = chosen if used is None else np.concatenate([used, chosen])
        return chosen

    def _generate_self_referential_fk(
        self,
        relationship: Relationship,
        table_data: Optional[pd.DataFrame],
        size: int,
    ) -> np.ndarray:
        """Generate a self-referential FK as a forest (orgs.parent_org_id → orgs.org_id).

        A hierarchy is not "any row may point at any row minus itself". That
        rule permits cycles (two orgs naming each other as parent, or a
        four-hop loop), and without roots every node has a parent, so a cycle
        is arithmetically unavoidable.

        This builds a forest instead, and does it by construction rather than by
        repair: rows are given a fixed order, and a row may only reference a row
        EARLIER in that order. Backwards-only references cannot form a cycle, at
        any depth, without a check. Rows from previous batches count as earlier,
        which keeps the guarantee across batches.

        Roots come from two places: the first row has nothing earlier to point
        at, and a declared ``null_rate`` on the column makes as many more as
        asked for. The column keeps its own dtype, so an integer hierarchy stays
        integer instead of decaying to object.
        """
        context_ids = np.asarray(self._get_parent_ids(relationship))

        own_ids: Optional[np.ndarray] = None
        if table_data is not None and relationship.parent_key in table_data.columns:
            own_ids = pd.Series(table_data[relationship.parent_key]).to_numpy()

        if own_ids is None or len(own_ids) != size:
            # Without the row's own key there is no order to reference
            # backwards along, so fall back to whatever already exists.
            if len(context_ids) == 0:
                warn(
                    f"Self-referential foreign key '{relationship.child_key}' in "
                    f"'{relationship.child_table}': no '{relationship.parent_key}' "
                    f"values available yet (declare '{relationship.parent_key}' "
                    f"before '{relationship.child_key}'). Emitting NULLs to "
                    f"preserve integrity.",
                    ConformanceWarning,
                )
                return np.array([None] * size, dtype=object)
            return self.rng.choice(context_ids, size=size)

        # A partitioned hierarchy nests inside its partition: an org's parent
        # org belongs to the same tenant. Backwards-only references still give
        # acyclicity, now within each partition independently.
        cols = [c for c in (getattr(relationship, "partition_by", None) or [])
                if table_data is not None and c in table_data.columns]
        if cols:
            groups = (table_data[cols[0]] if len(cols) == 1
                      else pd.MultiIndex.from_frame(table_data[cols]))
            codes, _ = pd.factorize(pd.Index(groups))
        else:
            codes = np.zeros(size, dtype="int64")

        # A hierarchy dated by one moment (a reply and the comment it
        # answers, both ``commented_at``) orders its rows by that moment, so
        # a row's parent is never later than the row itself.
        moments = self._self_reference_moments(relationship, table_data, size)
        order_of = (np.arange(size) if moments is None
                    else np.argsort(moments, kind="stable"))
        values = np.empty(size, dtype=own_ids.dtype)
        roots = np.zeros(size, dtype=bool)
        for code in np.unique(codes):
            in_partition = codes[order_of] == code
            rows = order_of[in_partition]
            # Earlier rows of the same partition, in that order.
            rank = np.arange(rows.size)
            first = rank == 0
            roots[rows[first]] = True
            pick = (self.rng.random(rows.size) * np.maximum(rank, 1)).astype("int64")
            pick = np.minimum(pick, np.maximum(rank - 1, 0))
            values[rows] = own_ids[rows][pick]
        if not cols and len(context_ids) and moments is None:
            # No partition declared: rows from earlier batches are all older, so
            # the first row of this batch may reference them instead of rooting.
            fill = self.rng.choice(context_ids, size=int(roots.sum()))
            values[roots] = fill
            roots[:] = False

        if roots.any():
            # Object is the only dtype that can hold a null next to an int.
            values = values.astype(object)
            values[roots] = None
        return values

    @staticmethod
    def _self_reference_moments(relationship: Relationship, table_data: Optional[pd.DataFrame],
                                size: int) -> Optional[np.ndarray]:
        """Each row's moment as nanoseconds when a self-reference is dated by one column, else None.

        ``parent_time`` and ``child_time`` naming the same column make a
        row's parent one dated no later than the row. A row with no moment
        sorts first, so it can only start a tree.
        """
        column = relationship.child_time
        if (not column or relationship.parent_time != column or table_data is None
                or column not in table_data.columns):
            return None
        stamps = pd.to_datetime(table_data[column], errors="coerce")
        if len(stamps) != size:
            return None
        ns = stamps.to_numpy(dtype="datetime64[ns]").astype("int64")
        return np.where(stamps.isna().to_numpy(), np.iinfo("int64").min, ns)

    def _default_popularity_sigma(self, parent_table: str = "") -> float:
        """How unequal fan-out is when the schema does not say.

        Products, sellers and content are always concentrated: a few take
        most of the activity (sigma 1.1, children-per-parent Gini about
        0.55). People depend on the business. Stores and SaaS have repeat
        customers, but on a marketplace or a travel site most buyers buy
        once, and the store weighting invents repeat customers there (the
        miss the realism benchmark measured on Olist). So in those domains
        person-like parents get a mild weighting; everything else keeps the
        concentrated one.
        """
        domain = (self.config.domain or "").lower()
        if (domain in ("marketplace", "travel", "realestate")
                and self._PERSON_TABLE_RE.search(parent_table or "")):
            return 0.4
        return 1.1
