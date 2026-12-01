"""Module-level helpers of the simulator: name tests, time arithmetic, rounding and small records.

None of these read simulator state; :class:`DataSimulator` and its mixins
import them from here.
"""

import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Tuple

import numpy as np
import pandas as pd

from misata.conditions import rows_matching
from misata.exceptions import ConformanceWarning, warn
from misata.schema import Relationship, SchemaConfig

# Lookup/reference tables enumerate labels (property_types, order_statuses…);
# their label columns must be distinct and domain-appropriate.
_REFERENCE_TABLE_RE = re.compile(
    r"(?:^|_)(?:types?|status(?:es)?|categor(?:y|ies)|tiers?|levels?|"
    r"methods?|channels?|stages?|roles?|priorit(?:y|ies)|kinds?|classes|"
    r"segments?|sizes?|grades?|ranks?|bands?|brackets?)$",
    re.IGNORECASE,
)


# Column-name tokens whose values are money-like and therefore right-skewed in
# the real world (most rows low, a long upper tail). When only bounds are
# declared, these default to a skewed draw instead of a symmetric bell curve.
_MONETARY_TOKENS = (
    "salary", "income", "wage", "revenue", "amount", "balance", "price",
    "cost", "fee", "payment", "wealth", "net_worth", "networth", "mrr", "arr",
    "gmv", "spend", "budget", "donation", "deposit", "premium", "payout",
    "invoice_total", "order_total", "subtotal", "compensation", "earnings",
)


def _is_monetary_name(name: str) -> bool:
    n = name.lower()
    return any(tok in n for tok in _MONETARY_TOKENS)


# Column-name tokens that denote a non-negative count/quantity.
_COUNT_TOKENS = (
    "count", "quantity", "qty", "num_", "number_of", "num", "items",
    "units", "attempts", "visits", "sessions", "orders", "clicks", "views",
    "logins", "purchases", "children", "employees", "seats", "licenses",
    "tickets", "messages", "comments", "likes", "shares", "followers",
    "reviews", "ratings_count", "stock", "inventory", "age", "days", "weeks",
    "months", "years", "hours", "minutes",
)


def _is_count_name(name: str) -> bool:
    n = name.lower()
    return any(tok in n for tok in _COUNT_TOKENS)


# Semantic base rates for boolean columns. A default of 0.5 makes "is_fraud"
# true half the time, which no reviewer believes. Rare-event flags default low,
# healthy-state flags default high; anything unmatched stays a coin flip.
_BOOL_RARE_TRUE = (      # ~3% true
    "fraud", "chargeback", "disputed", "flagged", "blocked", "banned",
    "suspended", "blacklist", "defaulted", "delinquent", "bounced",
    "is_deleted", "is_returned", "is_refunded", "is_churned", "is_cancelled",
    "is_canceled", "is_spam", "is_bot", "is_test", "is_fake",
)
_BOOL_COMMON_TRUE = (    # ~85% true
    "active", "is_active", "verified", "email_verified", "enabled",
    "confirmed", "subscribed", "opted_in", "opt_in", "approved", "valid",
    "in_stock", "available", "is_paid", "completed", "consent",
)
_BOOL_LOW_TRUE = (       # ~20% true
    "premium", "vip", "trial", "on_sale", "discounted", "gift", "featured",
    "is_admin", "is_staff", "returning",
)


# Intrinsic attributes of a parent entity: when a child shares one of these by
# exact name with an FK parent, the child's value is a copy of the parent's
# (a line item's unit_price is the product's price). Kept deliberately small so
# generic same-named columns (status, name, created_at) are never overwritten.
_TEMPLATE_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][\w]*)\}")

_PARENT_OWNED_ATTRS = {
    "unit_price", "price", "list_price", "category", "brand", "sku",
    "currency", "tax_rate", "product_name", "color", "size", "weight",
    "manufacturer", "supplier",
}


def _boolean_base_rate(name: str) -> float:
    n = name.lower()
    if any(tok in n for tok in _BOOL_RARE_TRUE):
        return 0.03
    if any(tok in n for tok in _BOOL_COMMON_TRUE):
        return 0.85
    if any(tok in n for tok in _BOOL_LOW_TRUE):
        return 0.20
    return 0.5


def _draw_right_skewed(rng, lo: float, hi: float, size: int) -> "np.ndarray":
    """Right-skewed draw bounded in [lo, hi]: most mass low, a realistic upper
    tail. Shapes income/price/revenue the way EDA expects (skew ~1-2), instead
    of the symmetric bell a normal(midpoint) produces."""
    import numpy as np

    z = rng.lognormal(mean=0.0, sigma=0.65, size=size)
    z = z / np.quantile(z, 0.995)          # scale so ~99.5th pct maps near 1
    z = np.clip(z, 0.0, 1.0)
    return lo + (hi - lo) * z


# Temporal eligibility for coverage: (parent birth in ns, child time in ns per
# row, last covered instant in ns of each parent that ends).
_Eligibility = Tuple[Dict[Any, int], np.ndarray, Dict[Any, int]]
_UNDATED = np.iinfo(np.int64).max


_NAT = np.iinfo(np.int64).min

_NS_PER_DAY = 86_400_000_000_000


def _first_ns(keys: Any, times: pd.Series) -> Tuple[pd.Index, np.ndarray]:
    """Each distinct key with its time in ns at the key's first row (``_NAT`` when missing)."""
    index = pd.Index(keys)
    first = ~index.duplicated(keep="first")
    ns = np.asarray(times.values).astype("datetime64[ns]").astype("int64")
    return index[first], ns[first]


def _ns_of(ids: np.ndarray, index: pd.Index, ns: np.ndarray) -> np.ndarray:
    """The time in ns of each of ``ids`` from ``_first_ns``'s output, ``_NAT`` for unknown ids."""
    pos = index.get_indexer(ids)
    return np.where(pos >= 0, ns[pos], _NAT)


def _warn_latest_misses(times: pd.DatetimeIndex, earliest: pd.DatetimeIndex,
                        base: pd.DatetimeIndex, bound: pd.Timestamp, over: np.ndarray, *,
                        date_only: bool, where: str, parent: str) -> None:
    """Count, in a ``ConformanceWarning`` each, the rows ``latest`` keeps from their gap.

    A row whose base is past ``latest`` keeps a time after it; a row in
    ``over`` whose base is within the minimum gap of ``latest`` lands before
    ``latest`` and so short of that gap.
    """
    shown = bound.date() if date_only else bound
    past = np.asarray((times > bound) & (base > bound), dtype=bool)
    if past.any():
        warn(f"{where}: {int(past.sum())} row(s) follow a time in {parent} already past "
             f"latest ({shown}); they keep a time after it, since one before latest would "
             f"precede {parent}. Bound {parent} by latest too, or move latest later.",
             ConformanceWarning)
    short = over & np.asarray(earliest > bound, dtype=bool)
    if short.any():
        gap = int((earliest[short] - base[short]).days.max())
        warn(f"{where}: {int(short.sum())} row(s) follow a time in {parent} within "
             f"min_delta_days ({gap}) of latest ({shown}); they land between it and latest, "
             f"short of the declared minimum gap. End {parent} {gap} day(s) before latest, "
             f"or move latest later.", ConformanceWarning)


def _end_map(ids: np.ndarray, ends: Optional[np.ndarray]) -> Dict[Any, int]:
    """Each parent's last covered instant, for the parents that end."""
    if ends is None:
        return {}
    return {pid: int(e) for pid, e in zip(ids, ends, strict=True) if e != _UNDATED}


def _in_force(eligibility: _Eligibility, parent: Any, row: int) -> bool:
    """Whether ``parent`` had started, and not yet ended, at ``row``'s moment."""
    born, child_ns, ended = eligibility
    moment = child_ns[row]
    start, end = born.get(parent), ended.get(parent)
    if start is not None and moment < start:
        return False
    return end is None or moment == _UNDATED or moment <= end


def _reachable_first(needed: list, eligibility: _Eligibility) -> list:
    """``needed`` with the parents some row of the batch can reach first, order kept otherwise.

    Rows are handed out in queue order, so a parent in force at no row's
    moment would hold the head of the queue for the whole batch and leave
    every parent behind it uncovered; it waits at the back for a later batch.
    """
    born, child_ns, ended = eligibility
    moments = np.sort(child_ns)
    if moments.size and moments[-1] == _UNDATED:
        return needed     # an undated row may go to any parent

    def reachable(parent: Any) -> bool:
        start = born.get(parent, np.iinfo(np.int64).min)
        end = ended.get(parent, _UNDATED)
        first = np.searchsorted(moments, start, side="left")
        return bool(first < moments.size and moments[first] <= end)

    reach = {parent: reachable(parent) for parent in dict.fromkeys(needed)}
    return [p for p in needed if reach[p]] + [p for p in needed if not reach[p]]


def _prefix_draw(u: np.ndarray, alive: np.ndarray,
                 cumulative: Optional[np.ndarray] = None) -> np.ndarray:
    """An index below each ``alive`` count, from the uniform draws ``u``.

    Uniform over ``[0, alive)`` without ``cumulative``; with it, the running
    sum of per-index weights, each index is drawn in proportion to its weight
    within its row's prefix. One draw per row either way.
    """
    if cumulative is None:
        return np.minimum((u * alive).astype("int64"), alive - 1)
    targets = u * cumulative[alive - 1]
    return np.minimum(np.searchsorted(cumulative, targets, side="right"), alive - 1)


def _causal_start(df: pd.DataFrame, rel: Relationship, birth: pd.Series) -> pd.Series:
    """The time a child row must not place before its parent's birth.

    A relationship that declares the child's own ``child_time`` holds that
    moment to the parent: an earlier time on the row (the head of a declared
    gap that ends at ``child_time``) may legitimately predate the parent.
    Otherwise, and on a row with no ``child_time``, the row's earliest
    causal time, ``birth``, is held.
    """
    column = rel.child_time
    if (column is None or rel.child_time_table is not None or column not in df.columns
            or not pd.api.types.is_datetime64_any_dtype(df[column])):
        return birth
    return df[column].fillna(birth)


def _datetime_range_ns(start: "pd.Timestamp", end: "pd.Timestamp") -> "tuple[int, int]":
    """Sampling bounds ``[low, high)`` in nanoseconds for a declared range that includes its end.

    An ``end`` at midnight names a day and covers all of it, so a
    single-date range (the natural way to say "everything on launch day")
    is that day; an ``end`` with a time of day is the last instant drawn. A
    reversed range is swapped with a warning instead of crashing with
    ``low >= high``.
    """
    if end < start:
        warn(
            f"date range start {start.date()} is after end {end.date()}; swapping",
            ConformanceWarning,
        )
        start, end = end, start
    if end.normalize() == end:
        return start.value, (end + pd.Timedelta(days=1)).value
    return start.value, end.value + 1


def _day_range(start: "pd.Timestamp", end: "pd.Timestamp") -> "tuple[int, int]":
    """Whole days ``[first, last + 1)``, counted from the epoch, of a declared range including its end day."""
    low, high = _datetime_range_ns(start, end)
    return low // _NS_PER_DAY, (high - 1) // _NS_PER_DAY + 1


def _lognormal_mu_sigma(mean: float, std: float, minimum=None) -> "tuple[float, float]":
    """Resolve lognormal (mu, sigma) from `mean`/`std`, disambiguating the
    log-space-vs-arithmetic convention.

    The arithmetic reading is `sigma = sqrt(ln(1+(std/mean)^2))`,
    `mu = ln(mean) - sigma^2/2`. But a small `mean` (≤ 20) paired with a large
    `min` (≥ 1000) can't be an arithmetic mean — the whole column would clip
    onto `min` (the canonical real-estate example: mean 12.5, min 80000 made
    every price 80000). There, `mean` is the log-space mu and `std` the sigma.
    """
    if mean <= 0:
        return (0.0, max(0.01, std))
    try:
        _min = float(minimum) if minimum is not None else None
    except (TypeError, ValueError):
        _min = None
    if mean <= 20 and _min is not None and _min >= 1000:
        sigma = std if 0 < std < 3 else 0.5
        return (mean, sigma)
    sigma = float(np.sqrt(np.log(1 + (std / mean) ** 2)))
    mu = float(np.log(mean) - 0.5 * sigma ** 2)
    return (mu, sigma)


def _null_column(df: pd.DataFrame, col_name: str, mask: "pd.Series") -> None:
    """Assign null to rows matching *mask* while preserving integer dtype fidelity.

    pandas upcasts int64 → float64 when you assign np.nan; the result is that ID
    and count columns print as 1.0 instead of 1.  This helper uses pandas nullable
    Int64 to keep the column integer-typed through null assignment.
    """
    if not mask.any():
        return
    if pd.api.types.is_integer_dtype(df[col_name].dtype):
        df[col_name] = df[col_name].astype("Int64")
        df.loc[mask, col_name] = pd.NA
    else:
        df.loc[mask, col_name] = np.nan


@dataclass
class GenerationResult:
    """Collected generation output with validation and advisory reports."""

    tables: Dict[str, pd.DataFrame]
    validation_report: Any
    reports: Dict[str, Any]
    tables_are_samples: bool = False
    table_row_counts: Dict[str, int] = field(default_factory=dict)


@dataclass
class _Pins:
    """Values a relationship's ``first_child`` sets on chosen rows of one batch.

    ``rows`` are batch positions; ``values`` maps each column to a scalar or
    to an array aligned with ``rows``: the child's time, already drawn when
    the key is, and the declared values, drawn after it. A column is written
    once it has been generated, so the columns drawn after it read the
    pinned value.
    """

    rows: np.ndarray
    values: Dict[str, Any]
    applied: set = field(default_factory=set)

    def apply(self, data: Dict[str, Any], frame: pd.DataFrame) -> None:
        """Write each pinned column generated so far and not yet written."""
        for column, value in self.values.items():
            if column in self.applied or column not in data:
                continue
            series = pd.Series(data[column]).copy()
            series.iloc[self.rows] = value
            data[column] = series.to_numpy()
            frame[column] = data[column]
            self.applied.add(column)


@dataclass
class _ParentSpans:
    """One relationship's parents in force over time, sorted by start.

    Read from the parent's context once and reused for every batch of the
    child while that context and the candidate parents stay the same.
    """

    context: pd.DataFrame
    parent_ids: np.ndarray
    known: np.ndarray            # candidates with a start, aligned to ``parent_ids``
    order: np.ndarray            # sorts the known candidates by start
    ids: np.ndarray              # the known candidates, sorted by start
    births: np.ndarray           # their starts in ns
    ends: Optional[np.ndarray]   # their last covered instants in ns, or None
    birth_of: Dict[Any, int]
    end_of: Dict[Any, int]

    def serves(self, context: pd.DataFrame, parent_ids: np.ndarray) -> bool:
        return self.context is context and (
            self.parent_ids is parent_ids
            or (len(self.parent_ids) == len(parent_ids)
                and np.array_equal(self.parent_ids, parent_ids)))


@dataclass
class _BufferPlan:
    """Which tables a run materialises whole, and the passes that need them."""

    tables: set
    whole_table_rules: set
    lifecycle_tables: set
    dyn_tables: set
    rollup_specs: list
    rollup_acc: Any
    xt_constraints: list
    group_share_specs: list
    waterfall_specs: list
    stock_flow_specs: list
    scd2_tables: set
    posted_tables: set = field(default_factory=set)


_MISSING = object()


_parent_match = rows_matching


def _truncate_text(values: np.ndarray, max_len: int) -> np.ndarray:
    """Cut strings longer than ``max_len``, at a word boundary when one is
    close, so a VARCHAR(40) column holds 40 characters of its sentence rather
    than failing the insert."""
    arr = np.asarray(values, dtype=object)
    lengths = np.fromiter((len(v) if isinstance(v, str) else 0 for v in arr),
                          dtype=np.int64, count=len(arr))
    long = lengths > max_len
    if not long.any():
        return values
    out = arr.copy()
    for i in np.flatnonzero(long):
        cut = out[i][:max_len]
        space = cut.rfind(" ")
        if space >= max_len * 0.6:
            cut = cut[:space]
        out[i] = cut.rstrip(" ,;:-")
    return out


def round_half_up(x: float) -> int:
    """Round to the nearest integer with ties going up: ``floor(x + 0.5)``."""
    return int(math.floor(x + 0.5))


def largest_remainder_split(quotas: List[float], total: int) -> List[int]:
    """Split ``total`` units over parts as close to their ``quotas`` as integers allow.

    Every part gets ``floor(quota)``; the units left over go to the parts with
    the largest fractional remainders, earlier parts first on ties, so the
    result is deterministic, sums to ``total`` and differs from each quota by
    less than one.
    """
    counts = [int(math.floor(q)) for q in quotas]
    if not counts:
        return counts
    leftover = total - sum(counts)
    order = sorted(range(len(quotas)), key=lambda i: (-(quotas[i] - counts[i]), i))
    for k in range(max(0, leftover)):
        counts[order[k % len(order)]] += 1
    return counts


def _with_rules_compiled(config: SchemaConfig, strict: bool) -> SchemaConfig:
    """``config`` with its bound domain rules compiled into the declarations that make them hold.

    A rule that cannot be compiled is left out here: strict generation
    refuses it in ``generate_all``, where feasibility reports it alongside
    every other conflict, and lenient generation warns once for each and
    generates without it.
    """
    if not getattr(config, "rules", None):
        return config
    from misata.rules.enforce import compile_rules

    compilation = compile_rules(config)
    if not strict:
        for conflict in compilation.conflicts:
            warn(f"{conflict.arithmetic}; generating without it. {conflict.remedy}",
                 ConformanceWarning)
    return compilation.schema


def _has_negative_zero(column: pd.Series) -> bool:
    """Whether a float column holds ``-0.0``; NaN and missing values are not zero."""
    values = column.to_numpy(dtype=float, na_value=np.nan)
    return bool((np.signbit(values) & (values == 0)).any())


def _rebatch(frames: Iterator[pd.DataFrame], size: int) -> Iterator[pd.DataFrame]:
    """The rows of ``frames``, in order, as frames of ``size`` rows; the last holds the rest.

    A source that yields only empty frames yields one empty frame, so a
    table with no rows still arrives with its columns.
    """
    pending: List[pd.DataFrame] = []
    held = 0
    empty: Optional[pd.DataFrame] = None
    emitted = False
    for frame in frames:
        if frame.empty:
            empty = frame
            continue
        start = 0
        while start < len(frame):
            take = min(size - held, len(frame) - start)
            pending.append(frame.iloc[start:start + take])
            held += take
            start += take
            if held == size:
                yield _joined(pending)
                pending, held, emitted = [], 0, True
    if pending:
        yield _joined(pending)
    elif not emitted and empty is not None:
        yield empty


def _joined(pieces: List[pd.DataFrame]) -> pd.DataFrame:
    """``pieces`` as one frame with a fresh row index."""
    if len(pieces) == 1:
        return pieces[0].reset_index(drop=True)
    return pd.concat(pieces, ignore_index=True)
