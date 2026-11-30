"""Stock-flow identities: inventory ledgers that reconcile to the unit.

For every SKU and every period:

    closing = opening + received - shipped
    opening of the next period = closing of this one

and shipments never exceed what is on hand, so no level goes negative.
Naively generated inventory data breaks all three within the first JOIN a
reviewer writes; this pass makes them true by construction, and the story
audit recomputes them from the rows.

A ledger declared with ``sources`` is not simulated but posted: its rows are
derived from the tables that post into it (:func:`derive_stock_flow`), an
optional fee is charged where a debit takes an entity's running balance
below its floor (:func:`post_fees`), and the entity table carries each
entity's final balance (:func:`write_entity_balance`). Amounts are summed
as whole units of ``10 ** -decimals``, each posting rounded half away from
zero, so every total and every comparison with a floor is exact and the
certificate recomputes the same integers in SQL.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import numpy as np
import pandas as pd

from misata.conditions import rows_matching
from misata.exceptions import ConformanceWarning, warn
from misata.schema import StockFlowFee, StockFlowIdentity, StockFlowSource

#: The ledger's columns, in the order a posted ledger table holds them.
LEDGER_FIELDS = ("sku_column", "period_column", "open_column", "received_column",
                 "shipped_column", "close_column")

#: Declared columns by table and name, for reading ``where`` values as their type.
Declared = Mapping[str, Mapping[str, Any]]


def apply_stock_flow(
    df: pd.DataFrame, spec: StockFlowIdentity, rng: np.random.Generator
) -> pd.DataFrame:
    """Rewrite SKU/period/quantity columns so the stock ledger chains exactly.

    Rows are assigned one per (SKU, period): full histories first, and when
    the row count is not a multiple of the period count, the final SKU gets a
    shorter history starting at the first period (the chain still holds on
    every consecutive pair it has). SKU identifiers reuse the generated
    column's values so their format survives.

    A declared ``opening`` fixes the SKUs and their first opening levels
    instead: one full history per declared SKU, in declaration order. Rows
    beyond that are dropped with a warning (strict generation refuses the
    mismatch before any data exists).
    """
    periods = [str(p) for p in (spec.periods or [])]
    needed = {spec.sku_column, spec.period_column, spec.open_column,
              spec.received_column, spec.shipped_column, spec.close_column}
    if not periods or not needed.issubset(df.columns):
        missing = sorted(needed - set(df.columns))
        if missing:
            warn(
                f"stock_flow on {spec.table}: missing column(s) {missing}; "
                f"skipping",
                ConformanceWarning,)
        return df
    n = len(df)
    P = len(periods)
    if n < 1:
        return df
    declared = list(spec.opening.items()) if spec.opening else None
    if declared is not None:
        need = len(declared) * P
        if n != need:
            warn(
                f"stock_flow on {spec.table}: the declared opening has "
                f"{len(declared)} SKU(s) over {P} period(s), which is {need} rows, "
                f"but the table has {n}; "
                + ("dropping the extra rows" if n > need else "the last SKUs get partial histories"),
                ConformanceWarning,)
            df = df.iloc[:need].reset_index(drop=True)
            n = len(df)
        n_full = min(n // P, len(declared))
        remainder = n - n_full * P
    else:
        n_full = n // P
        remainder = n - n_full * P
    if n_full == 0:
        warn(
            f"stock_flow on {spec.table}: {n} rows cannot host even one "
            f"full {P}-period history; the last SKU gets a partial history",
            ConformanceWarning,)
    histories: list[int] = [P] * n_full + ([remainder] if remainder else [])

    if declared is not None:
        pool = np.array([sku for sku, _ in declared], dtype=object)
    else:
        pool = pd.unique(df[spec.sku_column])
    if len(pool) < len(histories):
        warn(
            f"stock_flow on {spec.table}: only {len(pool)} distinct "
            f"{spec.sku_column} values for {len(histories)} SKUs; reusing "
            f"values with a suffix",
            ConformanceWarning,)
        extra = [f"{pool[i % max(len(pool), 1)]}-{i}"
                 for i in range(len(histories) - len(pool))]
        pool = np.concatenate([pool.astype(object), np.array(extra, dtype=object)])

    skus = np.empty(n, dtype=object)
    period_out = np.empty(n, dtype=object)
    opening = np.empty(n, dtype=np.int64)
    received = np.empty(n, dtype=np.int64)
    shipped = np.empty(n, dtype=np.int64)
    closing = np.empty(n, dtype=np.int64)

    lo = min(int(spec.starting_min), int(spec.starting_max))
    hi = max(int(spec.starting_min), int(spec.starting_max))
    pos = 0
    for s_i, k in enumerate(histories):
        level = declared[s_i][1] if declared is not None else int(rng.integers(lo, hi + 1))
        # Typical flow magnitudes scale with the starting level, so a
        # high-volume SKU moves more units than a slow one.
        typical = max(level // 3, 1)
        for p_i in range(k):
            row = pos
            pos += 1
            skus[row] = pool[s_i]
            period_out[row] = periods[p_i]
            opening[row] = level
            r = int(rng.poisson(typical))
            available = level + r
            s = min(int(rng.poisson(typical)), available)
            received[row] = r
            shipped[row] = s
            level = available - s
            closing[row] = level

    df[spec.sku_column] = skus
    df[spec.period_column] = period_out
    df[spec.open_column] = opening
    df[spec.received_column] = received
    df[spec.shipped_column] = shipped
    df[spec.close_column] = closing
    return df


# --------------------------------------------------------------------------- #
# Ledgers posted from source tables
# --------------------------------------------------------------------------- #

def sourced_tables(spec: StockFlowIdentity) -> list[str]:
    """The tables a posted ledger reads: its sources other than the fee table, and its entity."""
    fee_table = spec.fee.table if spec.fee is not None else None
    names = [s.table for s in spec.sources if s.table != fee_table]
    if spec.entity is not None:
        names.append(spec.entity.table)
    return list(dict.fromkeys(names))


def posted_tables(spec: StockFlowIdentity) -> list[str]:
    """The tables a posted ledger writes outright: the ledger and its fee table."""
    if not spec.sourced:
        return []
    return [spec.table] + ([spec.fee.table] if spec.fee is not None else [])


def read_columns(spec: StockFlowIdentity) -> list[tuple[str, str, str]]:
    """``(table, column, role)`` for every column a posted ledger reads.

    The sources' entity, time, amount and ``where`` columns, the entity's
    key, opening and fee-condition columns, and the fee trigger's id.
    """
    out = []
    for source in spec.sources:
        if spec.fee is not None and source.table == spec.fee.table:
            continue
        out += [(source.table, source.key, "key"), (source.table, source.time_column,
                                                    "time_column"),
                (source.table, source.amount_column, "amount_column")]
        out += [(source.table, column, "where") for column in source.where or {}]
    fee = spec.fee
    if fee is not None:
        out.append((fee.trigger, fee.trigger_id, "fee.trigger_id"))
        out += [(fee.trigger, column, "fee.where") for column in fee.where or {}]
    if spec.entity is not None:
        entity = spec.entity.table
        out.append((entity, spec.entity.key, "entity.key"))
        if spec.entity.opening_column:
            out.append((entity, spec.entity.opening_column, "entity.opening_column"))
        if fee is not None:
            if fee.floor_column:
                out.append((entity, fee.floor_column, "fee.floor_column"))
            out += [(entity, column, "fee.entity_where") for column in fee.entity_where or {}]
    return list(dict.fromkeys(out))


def written_columns(spec: StockFlowIdentity) -> list[tuple[str, str, str]]:
    """``(table, column, role)`` for every column a stock flow writes.

    Its six ledger columns and, when posted, the entity's balance and the
    fee table's entity, time, amount and reference columns.
    """
    out = [(spec.table, getattr(spec, field), field) for field in LEDGER_FIELDS]
    if spec.entity is not None and spec.entity.balance_column:
        out.append((spec.entity.table, spec.entity.balance_column, "entity.balance_column"))
    posting = spec.fee_source
    if spec.fee is not None and posting is not None:
        out += [(posting.table, posting.key, "key"),
                (posting.table, posting.time_column, "time_column"),
                (posting.table, posting.amount_column, "amount_column"),
                (posting.table, spec.fee.reference_column, "fee.reference_column")]
    return out


def ledger_columns(spec: StockFlowIdentity) -> list[str]:
    """The six ledger columns of ``spec``, in table order."""
    return [getattr(spec, field) for field in LEDGER_FIELDS]


def amount_units(values: Any, decimals: int) -> np.ndarray:
    """``values`` as whole units of ``10 ** -decimals``, rounded half away from zero.

    The product with ``10 ** decimals`` is taken in double precision and
    rounded exactly, as SQL ``ROUND`` rounds that product. A missing, NaN or
    infinite amount is zero units.
    """
    scaled = pd.to_numeric(pd.Series(values), errors="coerce").to_numpy(dtype=float)
    scaled = scaled * float(10 ** decimals)
    scaled[~np.isfinite(scaled)] = 0.0
    magnitude = np.abs(scaled)
    whole = np.floor(magnitude)
    return np.copysign(whole + ((magnitude - whole) >= 0.5), scaled).astype(np.int64)


def _from_units(units: np.ndarray, decimals: int) -> np.ndarray:
    return np.asarray(units, dtype=np.int64) / float(10 ** decimals)


def posting_times(values: Any) -> pd.Series:
    """``values`` as timestamps in UTC without a zone; a naive time is read as UTC."""
    stamps = pd.to_datetime(pd.Series(values), errors="coerce", utc=True, format="ISO8601")
    return stamps.dt.tz_localize(None)


def _period_codes(times: pd.Series, unit: str) -> np.ndarray:
    """An integer per period: months since year 0, or days since the epoch."""
    if unit == "month":
        return (times.dt.year * 12 + times.dt.month - 1).to_numpy(dtype=np.int64)
    return times.to_numpy(dtype="datetime64[D]").astype(np.int64)


def _period_labels(codes: np.ndarray, unit: str) -> np.ndarray:
    """``YYYY-MM`` or ``YYYY-MM-DD`` for each period code."""
    if unit == "month":
        return np.array([f"{code // 12:04d}-{code % 12 + 1:02d}" for code in codes.tolist()],
                        dtype=object)
    return np.datetime_as_string(codes.astype("datetime64[D]"), unit="D").astype(object)


def _source_frame(spec: StockFlowIdentity, index: int, source: StockFlowSource,
                  df: pd.DataFrame, declared: Declared | None) -> pd.DataFrame:
    """One row per posting of ``source``: entity, time, credit and debit units.

    ``row`` is the posting's position in ``df``; ``source`` its index in the
    ledger's sources. Rows outside ``where``, or with no entity or no time,
    do not post.
    """
    mask = np.ones(len(df), dtype=bool)
    if source.where:
        mask = rows_matching(df, source.where, (declared or {}).get(source.table))
    rows = np.flatnonzero(mask)
    sub = df.iloc[rows]
    units = amount_units(sub[source.amount_column].to_numpy(), spec.decimals)
    if source.direction == "in":
        credit, debit = units, np.zeros_like(units)
    elif source.direction == "out":
        credit, debit = np.zeros_like(units), units
    else:
        credit, debit = np.maximum(units, 0), np.maximum(-units, 0)
    frame = pd.DataFrame({"key": sub[source.key].to_numpy(),
                          "at": posting_times(sub[source.time_column].to_numpy()).to_numpy(),
                          "credit": credit, "debit": debit, "source": index, "row": rows})
    return frame[frame["key"].notna().to_numpy() & frame["at"].notna().to_numpy()]


def _postings(spec: StockFlowIdentity, sources: Mapping[str, pd.DataFrame],
              declared: Declared | None, skip: str | None = None) -> pd.DataFrame:
    """Every posting into the ledger, from each source present in ``sources``."""
    frames = [_source_frame(spec, i, source, sources[source.table], declared)
              for i, source in enumerate(spec.sources)
              if source.table in sources and source.table != skip]
    columns = ["key", "at", "credit", "debit", "source", "row"]
    frames = [frame for frame in frames if len(frame)]
    if not frames:
        return pd.DataFrame({name: pd.Series(dtype=object) for name in columns})
    return pd.concat(frames, ignore_index=True)


def _entity_units(spec: StockFlowIdentity, entity: pd.DataFrame | None,
                  column: str | None) -> pd.Series:
    """Each entity's ``column`` in units, keyed by entity; empty without one."""
    if entity is None or spec.entity is None or not column or column not in entity.columns:
        return pd.Series(dtype=np.int64)
    first = entity.drop_duplicates(subset=[spec.entity.key])
    values = pd.to_numeric(first[column], errors="coerce")
    units = pd.Series(amount_units(values.to_numpy(), spec.decimals),
                      index=first[spec.entity.key].to_numpy())
    return units[values.notna().to_numpy()]


def _openings(spec: StockFlowIdentity, entity: pd.DataFrame | None) -> pd.Series:
    column = spec.entity.opening_column if spec.entity is not None else None
    return _entity_units(spec, entity, column)


def derive_stock_flow(spec: StockFlowIdentity, sources: Mapping[str, pd.DataFrame],
                      entity: pd.DataFrame | None, *,
                      declared: Declared | None = None) -> pd.DataFrame:
    """The ledger ``spec`` posts from ``sources``, one row per entity and period.

    An entity's rows run from its first period with a posting to its last
    (``rows: span``, periods without postings carrying zero flows) or cover
    only the periods with postings (``active``). Periods are calendar days
    (``YYYY-MM-DD``) or months (``YYYY-MM``) of each posting's UTC time. The
    first row opens at the entity's ``opening_column`` (zero without one) and
    every later row at the previous closing. Rows are ordered by entity, then
    period. ``declared`` gives the sources' declared columns, so ``where``
    values are read as their column's type.
    """
    columns = ledger_columns(spec)
    posts = _postings(spec, sources, declared)
    if posts.empty:
        return pd.DataFrame({name: pd.Series(dtype=object if i < 2 else float)
                             for i, name in enumerate(columns)})
    codes, keys = pd.factorize(posts["key"], sort=True)
    unit = str(spec.period_unit)
    periods = _period_codes(pd.Series(posts["at"]), unit)
    flows = (pd.DataFrame({"entity": codes, "period": periods,
                           "credit": posts["credit"].to_numpy(np.int64),
                           "debit": posts["debit"].to_numpy(np.int64)})
             .groupby(["entity", "period"], sort=True)[["credit", "debit"]].sum())
    if spec.rows == "span":
        flows = _spanned(flows)
    entity_codes = flows.index.get_level_values("entity").to_numpy()
    period_codes = flows.index.get_level_values("period").to_numpy()
    credit = flows["credit"].to_numpy(np.int64)
    debit = flows["debit"].to_numpy(np.int64)
    opening = _openings(spec, entity).reindex(keys).fillna(0).to_numpy(np.int64)
    closing = opening[entity_codes] + _cumulative_by(entity_codes, credit - debit)
    ledger = pd.DataFrame({
        columns[0]: keys[entity_codes],
        columns[1]: _period_labels(period_codes, unit),
        columns[2]: _from_units(closing - credit + debit, spec.decimals),
        columns[3]: _from_units(credit, spec.decimals),
        columns[4]: _from_units(debit, spec.decimals),
        columns[5]: _from_units(closing, spec.decimals),
    })
    _warn_negative(spec, ledger)
    return ledger


def _spanned(flows: pd.DataFrame) -> pd.DataFrame:
    """``flows`` with a zero row for every period between an entity's first and last."""
    bounds = flows.reset_index().groupby("entity")["period"].agg(["min", "max"])
    lengths = (bounds["max"] - bounds["min"] + 1).to_numpy()
    entities = np.repeat(bounds.index.to_numpy(), lengths)
    starts = np.repeat(bounds["min"].to_numpy(), lengths)
    offsets = np.arange(lengths.sum()) - np.repeat(np.cumsum(lengths) - lengths, lengths)
    full = pd.MultiIndex.from_arrays([entities, starts + offsets], names=["entity", "period"])
    return flows.reindex(full, fill_value=0)


def _cumulative_by(groups: np.ndarray, values: np.ndarray) -> np.ndarray:
    """Running sums of ``values`` restarting at each new value of the sorted ``groups``."""
    total = np.cumsum(values)
    starts = np.r_[True, groups[1:] != groups[:-1]]
    before = (total - values)[starts]
    return total - np.repeat(before, np.diff(np.r_[np.flatnonzero(starts), len(groups)]))


def _warn_negative(spec: StockFlowIdentity, ledger: pd.DataFrame) -> None:
    if spec.allow_negative:
        return
    levels = ledger[[spec.open_column, spec.close_column]]
    negative = int((levels < 0).any(axis=1).sum())
    if negative:
        warn(f"stock_flow on {spec.table}: {negative} row(s) go below zero, because the "
             f"postings take more out than the entity holds; set allow_negative to "
             f"declare a ledger that may go negative", ConformanceWarning)


def write_entity_balance(entity: pd.DataFrame, ledger: pd.DataFrame,
                         spec: StockFlowIdentity) -> pd.DataFrame:
    """``entity`` with ``balance_column`` set to each entity's final balance.

    The final balance is the entity's last closing in ``ledger``, or its
    opening when nothing posted to it (zero without an opening column).
    """
    if spec.entity is None or not spec.entity.balance_column:
        return entity
    keys = entity[spec.entity.key]
    last = ledger.groupby(spec.sku_column, sort=False)[spec.close_column].last()
    opening = _from_units(_openings(spec, entity).reindex(keys.to_numpy()).fillna(0)
                          .to_numpy(np.int64), spec.decimals)
    final = keys.map(last).to_numpy(dtype=float)
    entity[spec.entity.balance_column] = np.where(np.isnan(final), opening, final)
    return entity


# --------------------------------------------------------------------------- #
# Fees charged when a debit takes the balance below the floor
# --------------------------------------------------------------------------- #

def _ranks(values: pd.Series) -> np.ndarray:
    """Each value's position in sorted order, ties kept in row order."""
    order = np.argsort(pd.factorize(values, sort=True)[0], kind="stable")
    ranks = np.empty(len(order), dtype=np.int64)
    ranks[order] = np.arange(len(order))
    return ranks


def _replay_order(posts: pd.DataFrame, tie: np.ndarray, codes: np.ndarray,
                  high_to_low: bool) -> np.ndarray:
    """Postings in replay order: entity, time, credits first then debits (smallest
    first, or largest first ``high_to_low``), the order of ``sources``, then ``tie``."""
    net = posts["credit"].to_numpy(np.int64) - posts["debit"].to_numpy(np.int64)
    size = np.where(high_to_low & (net < 0), net, -net)
    return np.lexsort((tie, posts["source"].to_numpy(np.int64), size, net < 0,
                       posts["at"].to_numpy(dtype="datetime64[ns]").astype(np.int64), codes))


def _chargeable(spec: StockFlowIdentity, keys: pd.Index, entity: pd.DataFrame | None,
                declared: Declared | None) -> np.ndarray:
    """Whether each entity in ``keys`` may be charged the fee."""
    fee = spec.fee
    if fee is None or not fee.entity_where:
        return np.ones(len(keys), dtype=bool)
    if entity is None or spec.entity is None:
        return np.zeros(len(keys), dtype=bool)
    table = spec.entity.table
    matched = entity[rows_matching(entity, fee.entity_where, (declared or {}).get(table))]
    return keys.isin(matched[spec.entity.key]).astype(bool)


def _replay(order: np.ndarray, postings: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray],
            entity_state: tuple[np.ndarray, np.ndarray, np.ndarray], fee: StockFlowFee,
            fee_units: int) -> list[int]:
    """The postings, by position, that a fee follows.

    ``postings`` holds each posting's entity code, net units, UTC day and
    whether it is an eligible trigger. Walks them in replay order keeping
    each entity's running balance and the fees it was charged that day; an
    eligible debit leaving the balance below the entity's floor (and, for a
    crossing charge, starting at or above it) is charged while the day's
    count is under ``max_per_day``, and the fee lowers the balance before
    the next posting.
    """
    codes, net, days, triggers = postings
    opening, floor, chargeable = entity_state
    each, cap = fee.charge == "each", fee.max_per_day
    charged: list[int] = []
    current, day, balance, today = -1, None, 0, 0
    for i in order.tolist():
        entity = codes[i]
        if entity != current:
            current, day, balance = entity, None, int(opening[entity])
        if days[i] != day:
            day, today = days[i], 0
        before = balance
        balance += int(net[i])
        if (triggers[i] and chargeable[entity] and balance < floor[entity]
                and (each or before >= floor[entity]) and (cap is None or today < cap)):
            charged.append(i)
            balance -= fee_units
            today += 1
    return charged


def post_fees(spec: StockFlowIdentity, sources: Mapping[str, pd.DataFrame],
              entity: pd.DataFrame | None, *,
              declared: Declared | None = None) -> pd.DataFrame:
    """The fees ``spec.fee`` charges, one row per triggering debit.

    Replays every posting except the fee table's own per entity in time order
    (see :class:`~misata.schema.StockFlowFee` for the order within a
    timestamp). Columns: ``reference`` (the trigger's ``trigger_id``),
    ``key``, ``time`` (the trigger's own time value) and ``amount``, in time
    order and then replay order.
    """
    fee = spec.fee
    empty = pd.DataFrame({"reference": [], "key": [], "time": [], "amount": []})
    if fee is None or fee.trigger not in sources:
        return empty
    posts = _postings(spec, sources, declared, skip=fee.table)
    if posts.empty:
        return empty
    trigger_index = next(i for i, s in enumerate(spec.sources) if s.table == fee.trigger)
    trigger = spec.sources[trigger_index]
    table = sources[fee.trigger]
    codes, keys = pd.factorize(posts["key"], sort=True)
    is_trigger = posts["source"].to_numpy(np.int64) == trigger_index
    rows = posts["row"].to_numpy(np.int64)
    tie = rows.copy()
    tie[is_trigger] = _ranks(table[fee.trigger_id])[rows[is_trigger]]
    eligible = np.ones(len(table), dtype=bool)
    if fee.where:
        eligible = rows_matching(table, fee.where, (declared or {}).get(fee.trigger))
    net = posts["credit"].to_numpy(np.int64) - posts["debit"].to_numpy(np.int64)
    triggers = is_trigger & (net < 0)
    triggers[is_trigger] &= eligible[rows[is_trigger]]
    floors = _entity_units(spec, entity, fee.floor_column)
    entity_state = (_openings(spec, entity).reindex(keys).fillna(0).to_numpy(np.int64),
                    floors.reindex(keys).fillna(int(amount_units([fee.floor], spec.decimals)[0]))
                    .to_numpy(np.int64),
                    _chargeable(spec, keys, entity, declared))
    fee_units = int(amount_units([fee.amount], spec.decimals)[0])
    days = posts["at"].to_numpy(dtype="datetime64[D]").astype(np.int64)
    order = _replay_order(posts, tie, codes, fee.order == "high_to_low")
    charged = _replay(order, (codes, net, days, triggers), entity_state, fee, fee_units)
    source_rows = rows[charged]
    out = pd.DataFrame({
        "reference": table[fee.trigger_id].to_numpy()[source_rows],
        "key": posts["key"].to_numpy()[charged],
        "time": table[trigger.time_column].to_numpy()[source_rows],
        "amount": _from_units(np.full(len(charged), fee_units), spec.decimals),
        "at": posts["at"].to_numpy()[charged],
    })
    return out.sort_values("at", kind="stable").drop(columns="at").reset_index(drop=True)
