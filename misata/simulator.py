"""
Core DataSimulator class for high-performance synthetic data generation.

This module implements vectorized data generation with support for:
- Topological sorting of table dependencies
- Vectorized column generation (NO LOOPS)
- Referential integrity enforcement
- Scenario event application
- Pure Python text generation (no external dependencies)
"""

import math
import os
import re
import zlib
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd

from misata.assets import AssetStore
from misata.conditions import rows_matching
from misata.curve_inheritance import TemporalDensityMap, resolve_inherits_curve_from
from misata.engines import FactEngine
from misata.exceptions import ConformanceWarning, MisataError, warn
# Use the original generators.py TextGenerator which supports seed
from misata.generators_legacy import TextGenerator
from misata.intervals import end_is_whole_day, gap_followers
from misata.noise import NoiseInjector
from misata.domain_priors import apply_domain_priors
from misata.dynamics import NS_PER_DAY
from misata.planning import GenerationPlanner
from misata.realism import EntityCoherenceEngine, RealisticTextGenerator, apply_realism_rules
from misata.reporting import ReservoirTableSampler, build_generation_report_bundle
from misata.schema import (Column, Relationship, ScenarioEvent, SchemaConfig, StockFlowFee,
                           StockFlowIdentity)
from misata.validation import StreamingDataValidator
from misata.vocabulary import SemanticVocabularyGenerator
from misata.workflows import WorkflowEngine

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
    """Sampling bounds for a declared date range, tolerating degenerate input.

    A single-date range (start == end, the natural way to say "everything on
    launch day") means "within that day". A reversed range is swapped with a
    warning instead of crashing with ``low >= high``.
    """
    if end < start:
        warn(
            f"date range start {start.date()} is after end {end.date()}; swapping",
            ConformanceWarning,
        )
        start, end = end, start
    if end == start:
        end = start + pd.Timedelta(days=1)
    return start.value, end.value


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


class DataSimulator:
    """
    High-performance synthetic data simulator.

    Generates synthetic datasets based on SchemaConfig definitions,
    using vectorized operations for maximum performance.

    Attributes:
        config: Schema configuration
        data: Generated dataframes (table_name -> DataFrame)
        text_gen: TextGenerator for entity generation
        rng: NumPy random generator for reproducibility
    """

    # Performance constants
    MAX_CONTEXT_ROWS = 50000  # Cap context storage for memory efficiency
    TEXT_POOL_SIZE = 10000    # Size of text value pools for vectorized sampling

    def __init__(self, config: SchemaConfig,
                 apply_semantic_fixes: bool = True, batch_size: int = 10_000,
                 smart_mode: bool = False, use_llm: bool = True,
                 custom_generators: Optional[Dict[str, Dict[str, Any]]] = None,
                 preloaded_context: Optional[Dict[str, pd.DataFrame]] = None,
                 skip_tables: Optional[Any] = None, strict: bool = True):
        """
        Initialize the simulator.

        Args:
            config: Schema configuration defining tables, columns, and relationships
            apply_semantic_fixes: Auto-fix column types based on semantic patterns
            batch_size: Number of rows to generate per batch
            smart_mode: Enable LLM-powered context-aware value generation
            use_llm: If smart_mode is True, whether to use LLM (vs curated fallbacks)
            custom_generators: Optional dict of ``{table: {column: callable}}`` where
                each callable receives ``(partial_df, context_tables)`` and returns a
                ``pd.Series`` or array of length ``len(partial_df)``.
            strict: Refuse declarations that cannot all hold, raising
                :class:`~misata.feasibility.InfeasibleSchema` before the first
                row is generated. False keeps the warn-and-resolve behaviour.
        """
        from misata.validation import validate_schema, repair_curve_time_columns
        # Repair before validating, not after: a curve's time_column can
        # arrive pointing at a plain categorical column (an LLM or a
        # compositional parser naming it "month" rather than typing it as a
        # date) regardless of which parser produced this schema. Repairing it
        # here, at the entry point every caller passes through, covers every
        # parser at once. repair_curve_time_columns documents the repair.
        # The simulator works on its own copy: repairs, presets and semantic
        # inference never reach the schema the caller holds.
        config = config.model_copy(deep=True)
        repair_curve_time_columns(config)
        if getattr(config, "preset", None):
            from misata.presets import apply_preset
            config = apply_preset(config, config.preset)
        config = _with_rules_compiled(config, strict)
        validate_schema(config)


        self.config = config
        self.strict = strict
        self.context: Dict[str, pd.DataFrame] = {}  # Lightweight context (IDs only)
        self._pk_store: Dict[str, np.ndarray] = {}  # Full PK arrays for FK sampling
        # Tables whose row count a pass decides (the fees a ledger posts).
        self._row_count_overrides: dict[str, int] = {}
        # Relationship key -> parents already given their first child, across
        # the batches of one generation of the child table.
        self._first_child_parents: dict[tuple[str, str, str, str], set] = {}
        self._span_cache: dict[tuple[str, str, str, str], _ParentSpans] = {}
        self._owed_cache: dict[tuple[str, str, str, str], tuple] = {}
        # Child table -> the values a first_child pins on rows of the batch
        # being drawn, applied as each pinned column is generated.
        self._batch_pins: dict[str, "_Pins"] = {}
        self._key_store: Dict[Tuple[str, str], np.ndarray] = {}  # the same for parent keys not named "id"
        # Relationship key -> every parent key matching its filters and its
        # min_children_when, in generation order. Kept whole rather than read
        # from the capped context, so a matching parent past the cap is owed
        # its children too.
        self._coverage_store: dict[tuple[str, str, str, str], np.ndarray] = {}
        # (table, column) -> values already emitted for a unique text column,
        # so uniqueness holds across batches rather than within one.
        self._unique_text_seen: Dict[tuple, set] = {}
        # (table, column) -> parent keys a unique foreign key has already used.
        self._unique_fk_used: Dict[Tuple[str, str], np.ndarray] = {}
        # (table, kind, column) -> the table-wide split of an exact rate over its
        # batches, keyed by each batch's starting row offset.
        self._exact_rate_state: Dict[tuple, Dict[int, int]] = {}
        # (table, kind, column, group) -> (rows seen, positives assigned) for
        # groups whose size is unknown before generation.
        self._exact_rate_totals: Dict[tuple, Tuple[int, int]] = {}
        self.text_gen = TextGenerator(seed=config.seed)
        self.batch_size = batch_size
        self.smart_mode = smart_mode
        self.use_llm = use_llm
        # custom_generators: {table_name: {col_name: callable(df, context) -> array}}
        self.custom_generators: Dict[str, Dict[str, Any]] = custom_generators or {}
        self._smart_gen = None  # Lazy init
        self._unique_pools: Dict[str, np.ndarray] = {}  # Store pre-generated unique values
        self._unique_counters: Dict[str, int] = {}      # Track usage of unique pools
        self._sequence_counters: Dict[str, int] = {}    # Stable counters for primary keys
        self._smart_pools: Dict[str, np.ndarray] = {}   # Cache smart value pools
        self._text_pools: Dict[str, np.ndarray] = {}    # Cache text pools for vectorized sampling
        # Temporal density of each curve-shaped parent table, so child tables can
        # inherit its shape. Populated after _generate_fact_table() and read during
        # FK and date generation.
        self._parent_temporal_density: Dict[str, TemporalDensityMap] = {}
        # Per-table, per-period running totals for relative curves across batches.
        # Structure: {table_name: {period_key: running_sum}}
        self._relative_curve_totals: Dict[str, Dict[str, float]] = {}

        # Apply semantic inference to fix column types
        if apply_semantic_fixes:
            from misata.semantic import apply_semantic_inference
            self.config.columns = apply_semantic_inference(self.config.columns)

        # Set random seed if provided — use default_rng only; never mutate
        # the process-global np.random state (makes concurrent generation safe).
        _init_seed = config.seed if config.seed is not None else None
        self.rng = np.random.default_rng(_init_seed)
        self.fact_engine = FactEngine(self.rng)
        self.noise_injector = NoiseInjector(_init_seed)
        self.generation_plan = GenerationPlanner(self.config, self.rng).build()
        realism = getattr(self.config, "realism", None)
        asset_store = AssetStore(getattr(realism, "asset_store_dir", None))
        self.domain_capsule = SemanticVocabularyGenerator(asset_store=asset_store).build_capsule(self.config)
        # Bundled registry capsules: when the schema clearly belongs to a
        # registry domain (keyword + column coverage), real curated vocabulary
        # attaches automatically — offline, deterministic, no LLM. Merged
        # BEFORE the user capsule so explicit capsules always win.
        try:
            from misata.capsule_registry import auto_attach_capsules
            _attached = auto_attach_capsules(self.config, self.domain_capsule)
            if _attached:
                self.domain_capsule.metadata["registry_capsules"] = _attached
        except Exception:  # noqa: BLE001 - registry capsules are an enhancement, never a failure mode
            pass
        # User-supplied capsule file: its vocabularies beat built-in pools.
        capsule_file = getattr(realism, "capsule_file", None)
        if capsule_file:
            from misata.capsules import load_capsule, merge_into
            self.domain_capsule = merge_into(self.domain_capsule, load_capsule(capsule_file))
        # Schema-embedded mini-capsule (LLM spends its world knowledge once at
        # design time): column-keyed vocabularies with non-default provenance,
        # so `_capsule_vocab_for_column` lets them beat built-in pools.
        schema_vocab = getattr(config, "vocabularies", None) or {}
        for _vname, _vvalues in schema_vocab.items():
            if not isinstance(_vvalues, (list, tuple)) or not _vvalues:
                continue
            from misata.domain_capsule import AssetProvenance
            _key = str(_vname).lower()
            # REPLACE, never append: the schema's explicit vocabulary is the
            # most specific intent and must beat registry/built-in pools.
            self.domain_capsule.vocabularies[_key] = [str(v) for v in _vvalues]
            self.domain_capsule.provenance.setdefault(_key, []).append(AssetProvenance(
                source_type="schema",
                source_name="schema-vocabulary",
                license_name="user",
            ))
        # Resolve locale: schema.realism.locale → schema.domain hint → default en_US
        self.locale = getattr(realism, "locale", None) or "en_US"
        self.realistic_text = RealisticTextGenerator(self.rng, capsule=self.domain_capsule, locale=self.locale, domain=getattr(config, 'domain', None))
        self.coherence_engine = EntityCoherenceEngine(self.rng, capsule=self.domain_capsule)
        # Locale-aware Faker for address/phone (legacy path)
        try:
            from misata.locales.registry import LocaleRegistry
            self._locale_faker = LocaleRegistry.global_instance().get_faker(self.locale)
        except Exception:  # noqa: BLE001 - Faker may reject any locale; the built-in generators stand in
            self._locale_faker = None
        self.workflow_engine = WorkflowEngine(self.rng)

        # Append mode: tables that already exist in a target database are not
        # regenerated, but their primary keys are loaded so children can draw
        # foreign keys from the real existing rows. FK sampling reads from
        # self.context / self._pk_store, so seeding those is all it takes.
        self._skip_tables: set = set(skip_tables or [])
        if preloaded_context:
            for _t, _df in preloaded_context.items():
                if _df is None or _df.empty:
                    continue
                self.context[_t] = _df.copy()
                if "id" in _df.columns:
                    self._pk_store[_t] = _df["id"].dropna().values
                self._record_coverage(_t, _df, append=False)

    def _anchor(self, *parts):
        """Scoped anchored RNG for one generation site (no-op in legacy mode).

        In anchored mode, every engine holding an ``rng`` is swapped to a
        stream derived from (seed, *parts) for the scope's duration, so the
        site's randomness depends only on its own stable name. That is what
        makes schema edits local: adding a column cannot shift any other
        column's stream. See :mod:`misata.anchor`.
        """
        from contextlib import nullcontext

        if getattr(self.config, "generation_mode", "anchored") != "anchored":
            return nullcontext(self.rng)
        from misata.anchor import anchored_rng
        holders = [self, self.fact_engine, self.realistic_text,
                   self.coherence_engine, self.workflow_engine]
        return anchored_rng(holders, self.config.seed, *parts)

    def _run_pass(self, pass_name: str, table_name: str, batch_key, fn, *args):
        """Run one post-generation pass under its own anchored stream."""
        with self._anchor("pass", pass_name, table_name, batch_key):
            return fn(*args)

    def _capsule_conditional_for_column(self, column_name: str, table_data, size: int):
        """Parent-conditioned capsule values for this column, else None.

        A capsule's conditional map ({"model": {"parent": "brand", "map":
        {"Rolex": ["Submariner", …]}}}) samples each row's value from the
        pool belonging to that row's parent value, so brand→model pairs stay
        coherent. Rows whose parent is unknown draw from the union pool.
        """
        capsule = self.domain_capsule
        if capsule is None or table_data is None or table_data.empty:
            return None
        spec = getattr(capsule, "conditional_vocabularies", {}).get(column_name.lower())
        if not spec or not isinstance(spec.get("map"), dict):
            return None
        parent_col = next(
            (c for c in table_data.columns if c.lower() == str(spec.get("parent", "")).lower()),
            None,
        )
        if parent_col is None:
            return None
        cmap = spec["map"]
        lower_map = {str(k).strip().lower(): v for k, v in cmap.items() if v}
        union = [v for vals in cmap.values() for v in vals]
        if not union:
            return None
        parents = table_data[parent_col].astype(str).values[:size]
        out = [
            self.rng.choice(lower_map.get(p.strip().lower(), union))
            for p in parents
        ]
        while len(out) < size:
            out.append(self.rng.choice(union))
        return np.array(out)

    def _capsule_price_band_for_column(self, column_name: str, table_data,
                                       size: int, params: Dict[str, Any]):
        """Per-row prices drawn inside the capsule's category band, else None.

        A capsule's price bands ({"price": {"parent": "category", "bands":
        {"Honey": [4, 25], "Laptops": [400, 3500]}}}) tie a price to the row's
        category: log-uniform inside the band (cheap-heavy, like real
        catalogs), most tags snapped to retail endings, never outside the
        band. Declared min/max intersect the band; rows with an unknown
        category draw from the union of all bands.
        """
        capsule = self.domain_capsule
        if capsule is None or table_data is None or table_data.empty:
            return None
        spec = getattr(capsule, "price_bands", {}).get(column_name.lower())
        if not spec or not isinstance(spec.get("bands"), dict):
            return None
        parent_col = next(
            (c for c in table_data.columns
             if c.lower() == str(spec.get("parent", "")).lower()),
            None,
        )
        if parent_col is None:
            return None
        bands = {str(k).strip().lower(): (float(v[0]), float(v[1]))
                 for k, v in spec["bands"].items()
                 if isinstance(v, (list, tuple)) and len(v) == 2}
        if not bands:
            return None
        union = (min(lo for lo, _ in bands.values()),
                 max(hi for _, hi in bands.values()))

        # Declared bounds intersect every band; an empty intersection means
        # the declaration contradicts the capsule, and the declaration wins.
        # Bounds invented by semantic fallback (a bare "price" column gets a
        # generic 0-1000) are not declarations and must not clip the band.
        if params.get("_semantic_default_bounds"):
            d_lo, d_hi = None, None
        else:
            d_lo, d_hi = params.get("min"), params.get("max")

        def _clip_band(lo: float, hi: float):
            if isinstance(d_lo, (int, float)):
                lo = max(lo, float(d_lo))
            if isinstance(d_hi, (int, float)):
                hi = min(hi, float(d_hi))
            return (lo, hi) if lo <= hi else None

        parents = table_data[parent_col].astype(str).str.strip().str.lower().values[:size]
        out = np.empty(size, dtype=float)
        decimals = int(params.get("decimals", 2) or 2)
        for value in np.unique(parents[:size]):
            mask = parents == value
            n = int(mask.sum())
            band = _clip_band(*bands.get(value, union))
            if band is None:
                return None
            lo, hi = band
            if hi <= lo:
                draws = np.full(n, lo)
            else:
                # Log-uniform: catalogs stack the cheap end of every band.
                draws = np.exp(self.rng.uniform(
                    np.log(max(lo, 0.01)), np.log(max(hi, 0.02)), n))
            if decimals >= 2 and hi - lo > 2:
                snap = self.rng.random(n) < 0.85
                endings = self.rng.choice([0.99, 0.95, 0.49, 0.00], size=n,
                                          p=[0.5, 0.14, 0.12, 0.24])
                draws = np.where(snap, np.floor(draws) + endings, draws)
            draws = np.clip(np.round(draws, decimals), lo, hi)
            out[mask] = draws
        if size > len(parents):
            lo, hi = _clip_band(*union) or union
            out[len(parents):] = np.round(
                np.exp(self.rng.uniform(np.log(max(lo, 0.01)),
                                        np.log(max(hi, 0.02)),
                                        size - len(parents))), decimals)
        return out

    def _capsule_vocab_for_column(self, column_name: str):
        """User-capsule vocabulary keyed by column name, else None.

        Only non-default provenance counts: built-in fallback pools must not
        hijack column-name matches.
        """
        capsule = self.domain_capsule
        if capsule is None:
            return None
        key = column_name.lower()
        values = capsule.vocabularies.get(key)
        if not values:
            return None
        provenances = capsule.provenance.get(key, [])
        if any(getattr(p, "source_name", "") != "misata-defaults" for p in provenances):
            return values
        return None

    _PROSE_NAME_RE = re.compile(
        r"(^|_)(description|desc|summary|body|subject|review|reviews|resolution|feedback|"
        r"comment|comments|bio|about|message|details|notes?|address|street)(_|$)|"
        r"^(review_title|review_text|ticket_title)$")
    _PRODUCT_TABLE_RE = re.compile(r"product|item|listing|catalog|sku|inventory|merchandise")

    def _prose_last(self, table_name: str, columns):
        """Generation order with prose after the columns it describes.

        A review is written about a rating, a ticket's subject about its
        category, priority and status, a product name about its category, an
        address in its row's city and country. Generating prose last gives
        each text generator the row it belongs to, whatever order the schema
        lists columns in. Output column order is unaffected, and anchored
        generation keeps every column's own random stream, so reordering
        changes no other column."""
        late, early = [], []
        is_product = bool(self._PRODUCT_TABLE_RE.search(table_name.lower()))
        for c in columns:
            p = c.distribution_params or {}
            n = c.name.lower()
            text_like = c.type == "text" and not p.get("choices") and not p.get("pattern")
            prose = bool(self._PROSE_NAME_RE.search(n))
            product_name = is_product and n in ("name", "title", "product_name", "item_name",
                                                "product_title", "listing_title")
            (late if text_like and (prose or product_name) else early).append(c)
        # Country before city before address: a city is drawn from its row's
        # country, so a bio or an address written later agrees with both.
        def geo_rank(c):
            n = c.name.lower()
            if n == "country" or n.endswith("_country"):
                return 0
            if n in ("state", "province", "region") or n.endswith("_state"):
                return 1
            return 2
        early = sorted(early, key=geo_rank)
        return early + late

    def _parent_text_context(self, table_name: str, table_data, size: int):
        """Each row's FK parent name and category, for prose that should name
        what it is about (a review naming its product)."""
        if table_data is None or getattr(table_data, "empty", True):
            return None
        for rel in self.config.relationships:
            if rel.child_table != table_name or rel.child_key not in table_data.columns:
                continue
            parent = self.context.get(rel.parent_table)
            if parent is None or rel.parent_key not in parent.columns:
                continue
            name_col = next((c for c in ("product_name", "name", "title", "item_name",
                                         "service_name", "plan_name", "listing_title")
                             if c in parent.columns), None)
            if name_col is None:
                continue
            idx = parent.drop_duplicates(rel.parent_key).set_index(rel.parent_key)
            keys = table_data[rel.child_key].values[:size]
            names = pd.Series(keys).map(idx[name_col]).tolist()
            cats = (pd.Series(keys).map(idx["category"]).tolist()
                    if "category" in idx.columns else None)
            names = ["" if v is None or (isinstance(v, float) and np.isnan(v)) else str(v)
                     for v in names]
            if sum(1 for v in names if v) < max(1, len(names) // 2):
                continue
            return {"name": names, "category": cats, "table": rel.parent_table}
        return None

    @staticmethod
    def _dependency_order(columns, follows: dict[str, str] | None = None):
        """Stable generation order where a column comes after the one it reads.

        A depends_on column comes after its parent (a review_text grouped by
        sentiment must see sentiment already generated, even if the schema
        declares it first), and a column named in ``follows`` comes after the
        column it maps to as well. Output column order is unaffected; callers restore
        the declared order afterwards. Cycles fall back to declared order.
        """
        follows = follows or {}
        names = {c.name for c in columns}
        order, placed = [], set()
        pending = list(columns)
        while pending:
            progressed = False
            for c in list(pending):
                dep = (c.distribution_params or {}).get("depends_on")
                needs = {str(dep).split(".")[0] if dep else None, follows.get(c.name)}
                if all(not parent or parent == c.name or parent not in names
                       or parent in placed for parent in needs):
                    order.append(c)
                    placed.add(c.name)
                    pending.remove(c)
                    progressed = True
            if not progressed:
                order.extend(pending)
                break
        return order

    def _eligibility_follows(self, table_name: str) -> dict[str, str]:
        """Columns that must be drawn after another, mapped to it.

        A relationship with ``parent_time`` and ``child_time`` draws each row's
        parent from those alive at the row's own time, so the key is generated
        after that time, or, when the time lives on another table
        (``child_time_table``), after the key that reaches it. A time derived
        from the parent itself (``relative_to``, ``inherits_curve_from``) needs
        the key first and keeps declared order. A column a ``first_child``
        sets comes after the key, which chooses the rows it is set on.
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
        return follows

    def _generate_template_text(self, column, params, table_data, size: int) -> np.ndarray:
        """Fill user-declared sentence templates per row.

        ``templates`` is a list of template strings, or a dict grouping
        template lists by the value of another column (``depends_on``; when
        absent, the grouping column is auto-detected as the table column
        whose values overlap the group keys). ``variables`` maps placeholder
        names to value pools. Placeholders without a pool are left intact
        and reported once, never guessed at.
        """
        tmpls = params.get("templates") or params.get("template")
        variables = {
            str(k).strip("{}").lower(): [str(v) for v in vs]
            for k, vs in (params.get("variables") or {}).items()
            if isinstance(vs, (list, tuple)) and vs
        }

        groups: Dict[str, List[str]] = {}
        if isinstance(tmpls, dict):
            groups = {
                str(k): ([v] if isinstance(v, str) else [t for t in v if isinstance(t, str)])
                for k, v in tmpls.items() if v
            }
            union = [t for ts in groups.values() for t in ts]
        elif isinstance(tmpls, str):
            union = [tmpls]
        else:
            union = [t for t in (tmpls or []) if isinstance(t, str)]
        if not union:
            return np.array([""] * size)

        parent_vals = None
        if groups and table_data is not None and not table_data.empty:
            parent_col = params.get("depends_on")
            if not (parent_col and parent_col in table_data.columns):
                # Auto-detect: the column whose values best overlap group keys.
                best, best_hits = None, 0
                for c in table_data.columns:
                    hits = len(set(table_data[c].astype(str).unique()) & set(groups))
                    if hits > best_hits:
                        best, best_hits = c, hits
                parent_col = best
            if parent_col:
                parent_vals = table_data[parent_col].astype(str).values

        missing: set = set()

        def _fill(match: "re.Match") -> str:
            pool = variables.get(match.group(1).lower())
            if pool is None:
                missing.add(match.group(1))
                return match.group(0)
            return pool[self.rng.integers(0, len(pool))]

        out = []
        for i in range(size):
            pool_t = union
            if parent_vals is not None and i < len(parent_vals):
                pool_t = groups.get(parent_vals[i]) or union
            t = pool_t[self.rng.integers(0, len(pool_t))]
            out.append(_TEMPLATE_PLACEHOLDER_RE.sub(_fill, t))
        if missing:
            warn(
                f"Column '{column.name}': no variable pool for placeholder(s) "
                f"{sorted(missing)}; left intact.",
                ConformanceWarning,
            )
        return np.array(out)

    def _sample_unique_ints(self, low: int, high: int, count: int) -> np.ndarray:
        """Draw `count` distinct integers from [low, high] without materializing
        the range. Collision probability is negligible because callers only use
        this when the range is at least 4x the requested count."""
        seen = np.array([], dtype=np.int64)
        while len(seen) < count:
            draw = self.rng.integers(
                low, high + 1, size=int((count - len(seen)) * 1.1) + 16
            )
            seen = np.unique(np.concatenate([seen, draw]))
        self.rng.shuffle(seen)  # np.unique sorts; restore randomness
        return seen[:count]

    def _generate_unique_text(self, text_type: str, size: int) -> np.ndarray:
        """Generate exactly `size` distinct text values for a unique column."""
        import uuid as _uuid

        _note_fn = lambda: str(self.realistic_text.microtext.notes(1)[0])  # noqa: E731
        _uuid_fn = lambda: str(_uuid.UUID(bytes=self.rng.bytes(16), version=4))  # noqa: E731
        _json_fn = lambda: '{"status": "active"}'  # noqa: E731
        method_map = {
            "uuid":       _uuid_fn,
            "json":       _json_fn,
            "name":       self.text_gen.name,
            "email":      self.text_gen.email,
            "company":    self.text_gen.company,
            "address":    self.text_gen.full_address,
            "phone":      self.text_gen.phone_number,
            "url":        self.text_gen.url,
            "sentence":   _note_fn,
            "word":       self.text_gen.word,
        }
        gen_fn = method_map.get(text_type, _note_fn)
        seen: set = set()
        results: list = []
        max_attempts = size * 10
        attempts = 0
        while len(results) < size and attempts < max_attempts:
            val = gen_fn()
            if val not in seen:
                seen.add(val)
                results.append(val)
            attempts += 1
        # If we still need more (pool exhausted), append with suffix
        while len(results) < size:
            results.append(f"{gen_fn()}_{len(results)}")
        return np.array(results)

    def _get_smart_gen(self):
        """Lazy initialize SmartValueGenerator."""
        if self._smart_gen is None:
            try:
                from misata.smart_values import SmartValueGenerator
                self._smart_gen = SmartValueGenerator()
            except Exception as exc:  # noqa: BLE001 - smart values are optional; generation warns and continues
                warn(f"Smart value generation unavailable: {exc}")
                self._smart_gen = None
        return self._smart_gen

    def _get_realism_config(self) -> Any:
        """Return the optional realism configuration."""
        return getattr(self.config, "realism", None)

    def _planned_row_count(self, table_name: str, fallback: int) -> int:
        """Resolve row count from the planning stage, or from the pass that owns the rows."""
        if table_name in self._row_count_overrides:
            return self._row_count_overrides[table_name]
        return self.generation_plan.row_count_for(table_name, fallback)

    def _text_strategy_for(self, table_name: str, column_name: str) -> Optional[str]:
        """Resolve planner-selected text strategy for a column."""
        realism = self._get_realism_config()
        if realism is None or realism.text_mode != "realistic_catalog":
            return None
        return self.generation_plan.text_strategy_for(table_name, column_name)

    def _workflow_for_table(self, table: Any) -> Optional[str]:
        """Return configured workflow preset for a table."""
        realism = self._get_realism_config()
        if realism is None or realism.workflow_mode == "off":
            return None
        workflow_preset = getattr(table, "workflow_preset", None)
        if not workflow_preset:
            return None
        return workflow_preset

    def topological_sort(self) -> List[str]:
        """
        Determine table generation order using topological sort.

        Parent tables must be generated before child tables to ensure
        referential integrity.

        Returns:
            List of table names in dependency order

        Raises:
            ValueError: If circular dependencies are detected
        """
        # Build adjacency list and in-degree map
        graph = defaultdict(list)
        in_degree = {table.name: 0 for table in self.config.tables}

        for rel in self.config.relationships:
            # Skip self-referential FKs (e.g. employee.manager_id → employee).
            # The table must be generated first as a whole; the self-FK is
            # handled by sampling from already-generated rows in the same table.
            if rel.parent_table == rel.child_table:
                continue
            graph[rel.parent_table].append(rel.child_table)
            in_degree[rel.child_table] += 1

        # Kahn's algorithm for topological sort
        queue = deque([name for name, degree in in_degree.items() if degree == 0])
        sorted_tables = []

        while queue:
            table_name = queue.popleft()
            sorted_tables.append(table_name)

            for neighbor in graph[table_name]:
                in_degree[neighbor] -= 1
                if in_degree[neighbor] == 0:
                    queue.append(neighbor)

        # Check for circular dependencies; break them gracefully if present
        if len(sorted_tables) != len(self.config.tables):
            remaining = [t.name for t in self.config.tables if t.name not in sorted_tables]
            while remaining:
                best_table = min(remaining, key=lambda t: in_degree.get(t, 0))
                sorted_tables.append(best_table)
                remaining.remove(best_table)
                for neighbor in graph[best_table]:
                    in_degree[neighbor] -= 1
                    if in_degree[neighbor] <= 0 and neighbor in remaining:
                        queue.append(neighbor)
                while queue:
                    next_tbl = queue.popleft()
                    if next_tbl in remaining:
                        sorted_tables.append(next_tbl)
                        remaining.remove(next_tbl)
                        for neighbor in graph[next_tbl]:
                            in_degree[neighbor] -= 1
                            if in_degree[neighbor] <= 0 and neighbor in remaining:
                                queue.append(neighbor)

        return sorted_tables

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

    def _lifecycle_timestamps(self, table_name: str) -> set:
        """Per-state timestamp columns a lifecycle on this table owns."""
        owned: set = set()
        for spec in (getattr(self.config, "lifecycles", None) or []):
            if spec.table == table_name:
                owned.update(spec.timestamp_columns())
        return owned

    def _derived_time_columns(self, table_name: str) -> set:
        """Timestamps that are consequences rather than causes.

        A causality pass asks "when did this parent come into existence" and
        answers with its earliest date. That is wrong for any timestamp the row
        acquires *later*: an ingest time written by a LateArrival declaration,
        or a per-state lifecycle timestamp. Including them makes the parent look
        older than it is and produces spurious "child precedes parent" findings.
        """
        derived: set = set()
        for spec in (getattr(self.config, "late_arrivals", None) or []):
            if spec.table == table_name:
                derived.add(spec.ingest_time)
        for spec in (getattr(self.config, "lifecycles", None) or []):
            if spec.table == table_name:
                derived.update(spec.timestamp_columns())
        return derived

    def _refresh_context(self, table_name: str, df: pd.DataFrame) -> None:
        """Replace a table's cached context after a whole-table rewrite.

        Context is normally accumulated batch by batch during generation. When
        a pass rewrites columns over the finished table (a lifecycle rewriting
        ``status``), the cache still holds the pre-rewrite values, and any child
        whose relationship filters on those columns would be matched against
        stale state. Rebuilding from the final frame keeps filters honest.

        Primary keys are untouched by such passes, so ``_pk_store`` stays valid.
        The parents owed children under ``min_children_when`` are recomputed
        from the final frame for the same reason.
        """
        self._record_coverage(table_name, df, append=False)
        cols = self._collect_context_columns(table_name, df)
        if not cols:
            return
        ctx_df = df[cols].copy()
        if len(ctx_df) > self.MAX_CONTEXT_ROWS:
            ctx_df = ctx_df.sample(
                n=self.MAX_CONTEXT_ROWS,
                random_state=int(self.rng.integers(0, 2**31)),
            )
        self.context[table_name] = ctx_df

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

    def _declared_columns(self, table_name: str) -> dict[str, Any]:
        """``table_name``'s declared columns by name, the types its conditions are read as."""
        return {c.name: c for c in self.config.get_columns(table_name)}

    # ----------------------------------------------------------------- #
    # temporal eligibility
    # ----------------------------------------------------------------- #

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
        if orphaned.any():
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
        from misata.feasibility import (first_child_time_problem, first_child_value_problem,
                                        first_child_values)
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

        ni = self._reassign_rows(values, needed, batch, count, floor, eligibility, partition)
        seen.update(values.tolist())
        state[rel_key] = (seen, rows_so_far + len(values), warned, list(dict.fromkeys(owed_all[ni:])))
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
                       partition: tuple[dict[Any, Any], np.ndarray] | None) -> int:
        """Point rows of ``values`` at the ``needed`` parents, in place; return how many were placed.

        A row is taken only from a parent holding more than ``floor`` of it,
        so no parent drops under what it is owed, and given only to a parent
        in force at the row's moment (``eligibility``) and shares its
        partition (``partition``). Rows are visited in a seeded random order.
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
        return ni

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

        values = np.empty(size, dtype=own_ids.dtype)
        roots = np.zeros(size, dtype=bool)
        for code in np.unique(codes):
            rows = np.flatnonzero(codes == code)
            # Earlier rows of the same partition, in insertion order.
            rank = np.arange(rows.size)
            first = rank == 0
            roots[rows[first]] = True
            pick = (self.rng.random(rows.size) * np.maximum(rank, 1)).astype("int64")
            pick = np.minimum(pick, np.maximum(rank - 1, 0))
            values[rows] = own_ids[rows][pick]
        if not cols and len(context_ids):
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

    def _feeds_custom_generator(self, table_name: str) -> bool:
        """True when a descendant of this table has a custom generator.

        A custom generator may read any parent row through ``ctx.parent()``
        and any ancestor's rows through ``ctx.tables``, following its keys up
        (a credit's account's customer's salary).
        """
        seen = {table_name}
        frontier = [table_name]
        while frontier:
            parent = frontier.pop()
            for rel in self.config.relationships:
                child = rel.child_table
                if rel.parent_table != parent or child in seen:
                    continue
                if self.custom_generators.get(child) or any(
                        (c.distribution_params or {}).get("generator")
                        for c in self.config.columns.get(child, [])):
                    return True
                seen.add(child)
                frontier.append(child)
        return False

    def _collect_context_columns(self, table_name: str, df: pd.DataFrame) -> List[str]:
        """Return the columns that must be retained for future FK/date/depends_on lookups.

        Also retains the time column of any OutcomeCurve or RateCurve attached to
        this table, so child tables can weight FK sampling by temporal density
        (level-1 inheritance) without any additional config.
        """
        table = self.config.get_table(table_name)
        if table and table.is_reference:
            return list(df.columns)

        needed_cols = {"id"}

        # A descendant with a custom generator may read any ancestor
        # attribute through ctx.parent() and ctx.tables, so its ancestors
        # keep every column.
        if self._feeds_custom_generator(table_name):
            return list(df.columns)

        _head = table_name.lower().rstrip("s")
        for rel in self.config.relationships:
            # Temporal eligibility reads the parent's birth column, and reads
            # the child's effective time off whichever table owns the moment.
            # Both are looked up through the context, so both must survive
            # trimming or the declaration silently degrades to plain sampling.
            if rel.parent_time and rel.parent_table == table_name:
                needed_cols.update(filter(None, (rel.parent_time, rel.parent_end)))
            if rel.child_time and rel.child_time_table == table_name:
                needed_cols.add(rel.child_time)
                needed_cols.add(rel.parent_key)
            # A partitioned key reads the parent's partition columns through the
            # context, so they must survive trimming or the declaration quietly
            # degrades to ordinary sampling.
            if rel.partition_by and rel.parent_table == table_name:
                needed_cols.update(rel.partition_by)
            if rel.parent_table == table_name:
                needed_cols.add(rel.parent_key)
                # A child's amount is derived from this parent's price.
                needed_cols.update(c for c in ("price", "unit_price", "list_price")
                                   if c in df.columns)
                # Children's prose names its parent (a review names the
                # product it reviews), so the name and category survive.
                needed_cols.update(c for c in ("product_name", "name", "title", "item_name",
                                               "service_name", "plan_name", "listing_title",
                                               "category")
                                   if c in df.columns)
                if rel.filters:
                    needed_cols.update(rel.filters.keys())
                # Denormalized copies: a child column named like this parent's
                # own head-prefixed attribute (transactions.merchant_city ↔
                # merchants.merchant_city) is overwritten from the parent later,
                # so the parent's value must survive context trimming.
                for child_col in self.config.get_columns(rel.child_table):
                    cl = child_col.name.lower()
                    if (
                        cl.startswith(_head + "_")
                        and not cl.endswith("_id")
                        and child_col.name in df.columns
                    ):
                        needed_cols.add(child_col.name)
                    # A parent-owned attribute the child shares by exact name
                    # (order_item.unit_price <- product.unit_price) must survive
                    # trimming so the child can copy the parent's value.
                    elif (
                        cl in _PARENT_OWNED_ATTRS
                        and child_col.name in df.columns
                    ):
                        needed_cols.add(child_col.name)
                # Cross-table causality: if the child carries any date column, the
                # parent's own dates must survive trimming so a child event can be
                # constrained to postdate the parent (see _fix_cross_table_temporal).
                child_has_date = any(
                    c.type in ("date", "datetime")
                    for c in self.config.get_columns(rel.child_table)
                )
                if child_has_date:
                    for c in df.columns:
                        if pd.api.types.is_datetime64_any_dtype(df[c]):
                            needed_cols.add(c)

        for child_table in self.config.tables:
            child_cols = self.config.get_columns(child_table.name)
            for col in child_cols:
                if col.type == "date" and "relative_to" in col.distribution_params:
                    try:
                        parent_table, parent_col = col.distribution_params["relative_to"].split(".")
                    except ValueError:
                        continue
                    if parent_table == table_name:
                        needed_cols.add(parent_col)

                depends_on = col.distribution_params.get("depends_on")
                if not depends_on:
                    continue

                try:
                    fk_col, target_col = depends_on.split(".", 1)
                except ValueError:
                    continue

                for rel in self.config.relationships:
                    if (
                        rel.child_table == child_table.name
                        and rel.child_key == fk_col
                        and rel.parent_table == table_name
                    ):
                        needed_cols.add(target_col)

        # Retain the outcome/rate curve time column so child tables can weight
        # FK sampling by time (level-1 curve inheritance).
        for curve in getattr(self.config, "outcome_curves", []):
            if getattr(curve, "table", None) == table_name:
                needed_cols.add(getattr(curve, "time_column", "date"))
        for curve in getattr(self.config, "rate_curves", []):
            if getattr(curve, "table", None) == table_name:
                needed_cols.add(getattr(curve, "time_column", "date"))

        # Enterprise coherence: retain any column that a child-table FORMULA references
        # via `@this_table.column` (e.g. timesheets.billed = hours * @employees.hourly_rate
        # needs employees.hourly_rate in context, not just the PK). Without this the lookup
        # falls back to 0 and the derived value is wrong.
        import re as _re
        for child_table in self.config.tables:
            for col in self.config.get_columns(child_table.name):
                # row-formula references: formula: "hours * @employees.hourly_rate"
                formula = col.distribution_params.get("formula")
                if formula:
                    for ref_table, ref_col in _re.findall(r"@(\w+)\.(\w+)", formula):
                        if ref_table == table_name:
                            needed_cols.add(ref_col)
                # distribution.mean / distribution.std formula references:
                # mean: {formula: "@patients.hba1c_baseline"}
                for dist_param_key in ("mean", "std", "mu", "sigma"):
                    dist_val = col.distribution_params.get(dist_param_key)
                    if isinstance(dist_val, dict) and "formula" in dist_val:
                        for ref_table, ref_col in _re.findall(r"@(\w+)\.(\w+)", str(dist_val["formula"])):
                            if ref_table == table_name:
                                needed_cols.add(ref_col)

        return [column for column in needed_cols if column in df.columns]

    def _quantize_numeric(
        self,
        values: np.ndarray,
        table_name: str,
        column: Column,
        params: Dict[str, Any],
    ) -> np.ndarray:
        """Post-draw quantization: human-chosen quantities land on the values
        humans actually choose (slot-grid durations, charm prices, integer
        ages). Skipped when the column declares explicit choices/probabilities
        and opted out per column with ``quantize: False``."""
        if params.get("quantize") is False:
            return values
        if "choices" in params or params.get("probabilities") is not None or "formula" in params:
            return values

        from misata.quantization import apply_quantization, classify_quantization

        domain = getattr(self.config, "domain", None) or getattr(
            self._get_realism_config(), "domain_hint", None
        )
        profile = classify_quantization(column.name, table_name, domain)
        if profile is None:
            return values
        # Explicit decimals already define this percentage's precision.
        if profile == "percentage" and "decimals" in params:
            return values

        # Per-column stream: quantization never perturbs the main RNG sequence,
        # so adding/removing it leaves every other column's draws unchanged.
        quant_seed = zlib.crc32(
            f"quantize:{table_name}.{column.name}".encode()
        ) ^ (self.config.seed or 0)
        quant_rng = np.random.default_rng(quant_seed)

        arr = np.asarray(values)
        was_integer = np.issubdtype(arr.dtype, np.integer)
        out = apply_quantization(arr, profile, quant_rng)
        if "min" in params:
            out = np.maximum(out, params["min"])
        if "max" in params:
            out = np.minimum(out, params["max"])
        return out.astype(int) if was_integer else out

    def generate_column(
        self,
        table_name: str,
        column: Column,
        size: int,
        table_data: Optional[pd.DataFrame] = None,
    ) -> np.ndarray:
        """Generate a column, then hold a declared `unique` to its word.

        The text branch checks `column.unique` last, after four earlier returns
        (reference pools, conditional vocabularies, capsule vocabularies,
        patterns) that each ignore it. A capsule pool has a finite number of
        company names, so a unique column drawing from one collides as soon as
        the row count approaches the pool size, and Postgres rejects the insert.

        Enforcing it here rather than at those four sites is deliberate: this is
        the one function every column passes through, so a branch added later
        cannot route around the guarantee.

        A declared ``max_length`` (``VARCHAR(n)``, imported from DDL) is held
        here for the same reason: a value one character too long is a rejected
        insert, whichever branch produced it.
        """
        values = self._generate_column_raw(table_name, column, size, table_data)
        if column.name in self._lifecycle_timestamps(table_name):
            # The lifecycle writes these over the finished table. Until then
            # they are empty, so no pass reacts to placeholder dates; the draw
            # above still runs, keeping every other column's values unchanged.
            return np.full(size, np.datetime64("NaT"), dtype="datetime64[ns]")
        max_len = (column.distribution_params or {}).get("max_length")
        if max_len and column.type in ("text", "categorical") and len(values):
            values = _truncate_text(values, int(max_len))
        return values

    def _enforce_unique_text(self, table_name: str, column: Column,
                             values: np.ndarray) -> np.ndarray:
        """Disambiguate repeats in a column declared unique.

        Numeric columns have their own uniqueness machinery; this covers the
        text-shaped ones. Values are tracked across batches, because a table
        generated in several passes must be unique over the whole table, not
        within each chunk.
        """
        if not column.unique or values is None or len(values) == 0:
            return values
        if values.dtype.kind not in ("O", "U", "S"):
            return values

        seen = self._unique_text_seen.setdefault((table_name, column.name), set())
        out = list(values)
        is_uuid = (column.type == "uuid" or
                   column.distribution_params.get("text_type") == "uuid" or
                   getattr(column, "semantic", None) == "uuid")
        max_len = column.distribution_params.get("max_length")
        pattern = column.distribution_params.get("pattern")
        pattern = pattern if isinstance(pattern, str) else None

        def fit(base: str, suffix: str) -> str:
            # A disambiguating suffix must not push the value past its
            # declared width (VARCHAR(12) rejects "CUS-64120992 2").
            if max_len and len(base) + len(suffix) > int(max_len):
                base = base[: max(0, int(max_len) - len(suffix))]
            return base + suffix

        for i, val in enumerate(out):
            if val is None or (isinstance(val, float) and pd.isna(val)):
                continue
            text = str(val)
            if text not in seen:
                seen.add(text)
                continue
            # Suffix the repeat, or draw a fresh UUID or code. A collided code
            # gets another code of the same shape rather than " 2" appended,
            # which is not a code at all.
            fresh = (self._fresh_pattern_value(pattern, seen)
                     if pattern is not None and not is_uuid else None)
            if is_uuid:
                import uuid as _uuid
                candidate = str(_uuid.UUID(bytes=self.rng.bytes(16), version=4))
                while candidate in seen:
                    candidate = str(_uuid.UUID(bytes=self.rng.bytes(16), version=4))
            elif fresh is not None:
                candidate = fresh
            elif "@" in text:
                n = 2
                local, _, domain = text.partition("@")
                candidate = fit(local, f"{n}@{domain}")
                while candidate in seen:
                    n += 1
                    candidate = fit(local, f"{n}@{domain}")
            else:
                n = 2
                candidate = fit(text, f" {n}")
                while candidate in seen:
                    n += 1
                    candidate = fit(text, f" {n}")
            seen.add(candidate)
            out[i] = candidate
        return np.array(out, dtype=object)

    @staticmethod
    def _inner_column(name: str, spec: Any) -> Column:
        """A field or item spec as a Column, in YAML or dict-schema spelling."""
        from misata.compat import resolve_column_type
        if isinstance(spec, str):
            spec = {"type": spec}
        spec = dict(spec or {})
        raw = str(spec.pop("type", "text"))
        col_type = resolve_column_type(raw, where=f"field {name!r}")
        choices = spec.pop("enum", None) or spec.pop("choices", None)
        if choices:
            col_type = "categorical"
            spec["choices"] = list(choices)
        if raw in ("email", "phone", "url", "uuid") and col_type == "text":
            spec.setdefault("text_type", raw)
        for k in ("nullable", "unique", "description"):
            spec.pop(k, None)
        return Column(name=name, type=col_type, distribution_params=spec)

    def _generate_nested(self, table_name: str, column: Column, size: int,
                         table_data: Optional[pd.DataFrame]) -> list:
        """Python values (dicts or lists) for a json/array column."""
        params = column.distribution_params or {}

        def py(values) -> list:
            arr = np.asarray(values, dtype=object)
            out = []
            for v in arr:
                if isinstance(v, np.generic):
                    v = v.item()
                if isinstance(v, (pd.Timestamp, np.datetime64)):
                    v = pd.Timestamp(v).isoformat()
                if isinstance(v, float) and np.isnan(v):
                    v = None
                out.append(v)
            return out

        def decode(col: Column, values) -> list:
            # A nested json/array field comes back as JSON text; keep it a value.
            if col.type in ("json", "array"):
                import json as _json
                return [_json.loads(v) for v in values]
            return py(values)

        if column.type == "array":
            item = self._inner_column(params.get("item_name", f"{column.name}_item"),
                                      params.get("items", {"type": "text"}))
            lo = int(params.get("min_items", params.get("length", 0 if "max_items" in params else 1)))
            hi = int(params.get("max_items", params.get("length", max(lo, 3))))
            if lo < 0 or hi < lo:
                raise ValueError(f"{table_name}.{column.name}: need 0 <= min_items <= max_items")
            lengths = self.rng.integers(lo, hi + 1, size=size)
            total = int(lengths.sum())
            flat = decode(item, self.generate_column(table_name, item, total) if total else [])
            unique = bool(params.get("unique_items"))
            out, i = [], 0
            for n in lengths:
                chunk = flat[i:i + n]
                if unique:   # drop repeats, keep first-seen order
                    chunk = list({repr(v): v for v in chunk}.values())
                if params.get("sorted"):   # login times, version histories
                    chunk = sorted(chunk, key=lambda v: (v is None, v))
                out.append(chunk)
                i += n
            return out

        fields = params.get("fields") or {}
        if not fields:
            raise ValueError(
                f"{table_name}.{column.name} is type json but declares no fields; "
                f"give it fields: {{name: spec, ...}}")
        optional = set(params.get("optional") or [])
        opt_rate = float(params.get("optional_rate", 0.3))
        cols = {name: decode(self._inner_column(name, spec),
                             self.generate_column(table_name, self._inner_column(name, spec), size))
                for name, spec in fields.items()}
        drop = {name: self.rng.random(size) < opt_rate for name in optional if name in cols}
        rows = []
        for r in range(size):
            obj = {}
            for name, vals in cols.items():
                if name in drop and drop[name][r]:
                    continue
                obj[name] = vals[r]
            rows.append(obj)
        return rows

    def _call_custom_generator(self, fn, table_name: str, column: Column, size: int,
                               table_data: Optional[pd.DataFrame]) -> np.ndarray:
        """Run a user generator. Three calling conventions:

        - ``fn(ctx)``: one parameter, a :class:`misata.plugins.GenContext`
          (rows so far, aligned parent rows, a seeded rng). The recommended form.
        - ``fn(partial_df, context_tables)``: vectorised, the original form.
        - ``fn(row, col_name, context_tables)``: one scalar per row.
        """
        import inspect as _inspect
        import zlib as _zlib
        partial_df = table_data if table_data is not None else pd.DataFrame()
        try:
            nparams = len(_inspect.signature(fn).parameters)
        except (TypeError, ValueError):
            nparams = 2
        where = f"{table_name}.{column.name}"

        if nparams == 1:
            from misata.plugins import GenContext
            key = (table_name, column.name)
            calls = self.__dict__.setdefault("_custom_calls", {})
            batch = calls.get(key, 0)
            calls[key] = batch + 1
            seed = [int(self.config.seed or 0) & 0xFFFFFFFF,
                    _zlib.crc32(f"{table_name}.{column.name}".encode()), batch]
            ctx = GenContext(table=table_name, column=column.name, size=size,
                             rows=partial_df.reset_index(drop=True),
                             rng=np.random.default_rng(seed),
                             params=dict(column.distribution_params or {}),
                             tables=self.context,
                             _relationships=list(self.config.relationships))
            result = fn(ctx)
        elif nparams >= 3:
            if partial_df.empty:
                # The first column of a table has no row to pass; call once
                # per row with an empty one rather than returning zeros.
                result = [fn(pd.Series(dtype=object), column.name, self.context)
                          for _ in range(size)]
            else:
                result = partial_df.apply(
                    lambda row: fn(row, column.name, self.context), axis=1)
        else:
            result = fn(partial_df, self.context)

        if isinstance(result, pd.Series):
            result = result.to_numpy()
        arr = np.asarray(result)
        if arr.ndim == 0:
            raise ValueError(f"generator for {where} returned a scalar; return {size} values")
        if len(arr) != size:
            raise ValueError(
                f"generator for {where} returned {len(arr)} values for a batch of {size}")
        return arr

    def _fresh_pattern_value(self, pattern: str, seen: set, tries: int = 50) -> Optional[str]:
        """A pattern expansion not yet in ``seen``, or None if the pattern's
        space looks exhausted."""
        for _ in range(tries):
            cand = self.realistic_text._expand_pattern(pattern)
            if cand not in seen:
                return cand
        return None

    def _generate_column_raw(
        self,
        table_name: str,
        column: Column,
        size: int,
        table_data: Optional[pd.DataFrame] = None,
    ) -> np.ndarray:
        """
        Generate a single column using vectorized operations.

        Args:
            table_name: Name of the table being generated
            column: Column definition
            size: Number of values to generate
            table_data: Partially generated table (for columns that depend on other columns)

        Returns:
            Numpy array of generated values
        """
        # ========== CUSTOM CALLABLE GENERATOR ==========
        # Check before any other dispatch so user logic always wins.
        # Two calling conventions are accepted:
        #   vectorized: fn(partial_df, context_tables)  → array of length size
        #   per-row:    fn(row, col_name, context_tables) → scalar per row
        # The per-row form is detected by inspecting the callable's signature.
        _custom_fn = self.custom_generators.get(table_name, {}).get(column.name)
        _registered = (column.distribution_params or {}).get("generator")
        if _custom_fn is None and _registered:
            from misata.plugins import get_generator
            _custom_fn = get_generator(str(_registered))
        if callable(_custom_fn):
            return self._call_custom_generator(_custom_fn, table_name, column, size, table_data)

        # Apply domain priors as defaults — user-defined params always win.
        _domain = getattr(self.config, "domain", None) or getattr(
            getattr(self.config, "realism", None), "domain_hint", None
        )
        if _domain and column.type in ("int", "float"):
            params = apply_domain_priors(_domain, column.name, column.distribution_params)
        else:
            params = column.distribution_params

        # Apply locale-specific priors (salary/age) — overrides en_US domain defaults
        if column.type in ("int", "float") and self.locale != "en_US":
            from misata.domain_priors import apply_locale_priors
            params = apply_locale_priors(column.name, params, self.locale)

        # ========== CORRELATED COLUMN GENERATION ==========
        # If this column depends on another column's value, use conditional distribution
        if "depends_on" in params and table_data is not None:
            parent_col = params["depends_on"]
            mapping = params.get("mapping", {})

            parent_values = None
            if parent_col in table_data.columns:
                parent_values = table_data[parent_col].values
            elif "." in parent_col:
                # Handle foreign-key path lookup (e.g., "tenant_id.plan_type_id")
                try:
                    fk_col, target_col = parent_col.split(".", 1)
                    if fk_col in table_data.columns:
                        fk_values = table_data[fk_col].values
                        rel = next((r for r in self.config.relationships if r.child_table == table_name and r.child_key == fk_col), None)
                        if rel and rel.parent_table in self.context:
                            parent_df = self.context[rel.parent_table]
                            if target_col in parent_df.columns:
                                parent_map = parent_df.set_index(rel.parent_key)[target_col]
                                parent_values = parent_map.reindex(fk_values).values
                    else:
                        parent_values = None
                except Exception as e:  # noqa: BLE001 - an unresolved dependency warns and the column generates unmapped
                    warn(f"Failed to resolve cross-table dependency {parent_col}: {e}", ConformanceWarning)
            
            if parent_values is not None and mapping:
                
                # Check if it's numeric or categorical mapping
                first_key = next(iter(mapping.keys()))
                first_val = next(iter(mapping.values()))
                
                # Magic Reference Table Resolver: If mapping keys are strings but our values are ints (FKs)
                if isinstance(first_key, str):
                    for r_name, r_df in self.context.items():
                        r_table_config = self.config.get_table(r_name)
                        if r_table_config and r_table_config.is_reference and 'id' in r_df.columns:
                            str_cols = [c for c in r_df.columns if c != 'id']
                            if str_cols:
                                # Get the values
                                ref_vals = r_df[str_cols[0]].values
                                # If any key in mapping exists in the reference table values
                                if any(k in ref_vals for k in mapping.keys()):
                                    id_to_name = {str(k): v for k, v in r_df.set_index('id')[str_cols[0]].to_dict().items()}
                                    
                                    # Convert parent_values to strings if possible to match against id_to_name keys (which are also strings now)
                                    # Handle case where parent_values contains floats like 1.0 instead of 1
                                    def safe_str(v):
                                        return str(int(v)) if isinstance(v, (float, np.floating)) and not np.isnan(v) else str(v)
                                        
                                    parent_values = np.array([id_to_name.get(safe_str(val), val) for val in parent_values])
                                    break

                # Mapping keys arrive as JSON strings; parent values may be ints
                # (FK ids). Compare in the parent's type or every mask is empty
                # ("1" == 1 is False and the whole mapping silently no-ops).
                def _coerce_key(key):
                    if len(parent_values) > 0:
                        try:
                            return type(parent_values[0])(key)
                        except (TypeError, ValueError):
                            return key
                    return key

                if isinstance(first_val, dict) and any(k in first_val for k in ("mean", "mu", "value")):
                    # Numeric conditional distribution — supports three sub-types per key:
                    #   normal:    {"mean": 150, "std": 30}
                    #   lognormal: {"distribution": "lognormal", "mu": 5.0, "sigma": 0.4}
                    #   constant:  {"value": 0}
                    # Example: {"free": {"value": 0}, "pro": {"distribution": "lognormal", "mu": 5.0, "sigma": 0.3}}
                    values = np.zeros(size, dtype=float)
                    for key, dist in mapping.items():
                        compare_key = key
                        if len(parent_values) > 0:
                            target_type = type(parent_values[0])
                            try:
                                compare_key = target_type(key)
                            except (TypeError, ValueError):
                                pass

                        mask = parent_values == compare_key
                        count = int(mask.sum())
                        if count == 0:
                            continue

                        sub_dist = dist.get("distribution", "normal")
                        if "value" in dist:
                            values[mask] = float(dist["value"])
                        elif sub_dist == "lognormal":
                            mu    = float(dist.get("mu", 4.5))
                            sigma = float(dist.get("sigma", 0.5))
                            raw   = self.rng.lognormal(mu, sigma, count)
                            lo    = dist.get("min")
                            hi    = dist.get("max")
                            if lo is not None:
                                raw = np.clip(raw, lo, None)
                            if hi is not None:
                                raw = np.clip(raw, None, hi)
                            dec = dist.get("decimals")
                            if dec is not None:
                                raw = np.round(raw, dec)
                            values[mask] = raw
                        else:
                            mean = float(dist.get("mean", 50000))
                            std  = float(dist.get("std", mean * 0.1))
                            raw  = self.rng.normal(mean, std, count)
                            lo   = dist.get("min")
                            hi   = dist.get("max")
                            if lo is not None:
                                raw = np.clip(raw, lo, None)
                            if hi is not None:
                                raw = np.clip(raw, None, hi)
                            dec = dist.get("decimals")
                            if dec is not None:
                                raw = np.round(raw, dec)
                            values[mask] = raw

                    # Fill any unmatched rows with the default distribution
                    default = params.get("default", {"mean": 50000, "std": 10000})
                    if len(parent_values) > 0:
                        try:
                            target_type = type(parent_values[0])
                            safe_keys = [target_type(k) for k in mapping.keys()]
                        except (TypeError, ValueError):
                            safe_keys = list(mapping.keys())
                    else:
                        safe_keys = list(mapping.keys())

                    unmatched = ~np.isin(parent_values, safe_keys)
                    if unmatched.sum() > 0:
                        if default.get("distribution") == "lognormal":
                            values[unmatched] = self.rng.lognormal(
                                default.get("mu", 4.5), default.get("sigma", 0.5), int(unmatched.sum())
                            )
                        else:
                            values[unmatched] = self.rng.normal(
                                default.get("mean", 50000), default.get("std", 10000), int(unmatched.sum())
                            )
                    return values
                    
                elif isinstance(first_val, list):
                    # Categorical conditional (e.g., state based on country)
                    # mapping = {"USA": ["CA", "TX", "NY"], "UK": ["England", "Scotland"]}
                    values = np.empty(size, dtype=object)
                    for key, choices in mapping.items():
                        mask = parent_values == _coerce_key(key)
                        count = mask.sum()
                        if count > 0:
                            values[mask] = self.rng.choice(choices, count)
                    
                    # Default for unmatched
                    default_choices = params.get("default", ["Unknown"])
                    unmatched = values == None  # noqa
                    if unmatched.sum() > 0:
                        values[unmatched] = self.rng.choice(default_choices, unmatched.sum())
                    return values
                    
                elif isinstance(first_val, (int, float)):
                    # Probability-based boolean (e.g., churn probability based on plan)
                    # mapping = {"free": 0.3, "pro": 0.1, "enterprise": 0.05}
                    values = np.zeros(size, dtype=bool)
                    for key, prob in mapping.items():
                        mask = parent_values == _coerce_key(key)
                        count = mask.sum()
                        if count > 0:
                            values[mask] = self.rng.random(count) < prob
                    return values

        # ========== STRATIFIED PROFILES ==========
        # ``profiles`` lets one column carry different distributions per subgroup:
        #   profiles:
        #     - when: "arm == 'placebo'"
        #       distribution: normal
        #       mean: -0.35
        #       std: 0.50
        #     - when: "arm == 'high_dose'"
        #       distribution: normal
        #       mean: -1.25
        #       std: 0.55
        # Rows that don't match any profile get the column's top-level distribution.
        if "profiles" in params and table_data is not None and not table_data.empty:
            return self._generate_column_with_profiles(
                column, params["profiles"], params, table_data, size
            )

        # ========== STANDARD COLUMN GENERATION ==========

        # TEMPLATE TEXT — user-declared sentence templates with {placeholder}
        # slots filled per row from declared variable pools. Two shapes:
        #   templates: ["Our {connector} sync fails with {error_code}.", ...]
        #   templates: {"Integration": [...], "Bug": [...]}   (grouped: each
        #     row draws from the group matching another column's value, via
        #     "depends_on"; an Integration sentence never lands on a Bug row)
        # with variables: {"connector": ["Salesforce", "Snowflake", ...], ...}
        # Placeholders without a pool are left intact and warned about once —
        # reported, never guessed at.
        if params.get("templates") or params.get("template"):
            return self._generate_template_text(column, params, table_data, size)

        # CATEGORICAL
        if column.type == "categorical":
            if column.name.lower() == "country" and self.locale != "en_US":
                try:
                    from misata.locales.registry import LocaleRegistry
                    pack = LocaleRegistry.global_instance().get_pack(self.locale)
                    return np.array([pack.country_name] * size)
                except (ImportError, LookupError):
                    pass

            choices = params.get("choices", ["A", "B", "C"])
            # Accept "weights" as an alias for "probabilities" (matches dbldatagen
            # and user intuition; "probabilities" takes precedence if both given)
            user_declared_probs = bool(params.get("probabilities") or params.get("weights"))
            probabilities = params.get("probabilities") or params.get("weights") or None

            # Ensure choices is a list
            if not isinstance(choices, list):
                choices = list(choices)

            # Lookup/reference tables: when the table has ≤ len(choices) rows and
            # no explicit distribution was declared, sample without replacement so
            # every row carries a distinct label (e.g. a 4-row order_status table
            # gets four distinct statuses, not four draws that may repeat).
            sampling = params.get("sampling", "auto")
            # A lookup table enumerates its labels — weighted draws that
            # repeat ("cancelled" twice in a 5-row statuses table) are always
            # wrong there, so distinctness overrides declared probabilities.
            # When the declared choices are too FEW for the table (semantic
            # enrichment's generic 4-status list on a 5-row statuses table),
            # the head-noun reference pools supply proper distinct labels.
            _is_ref_table = bool(_REFERENCE_TABLE_RE.search(str(table_name or "")))
            if _is_ref_table and size > len(choices):
                ref_vals = self.realistic_text._reference_table_labels(
                    column.name, table_name, size
                )
                if ref_vals is not None:
                    return ref_vals
            if size <= len(choices) and (not user_declared_probs or _is_ref_table):
                values = self.rng.choice(choices, size=size, replace=False)
                return values

            # Real categorical data is never uniform: statuses, categories,
            # countries and payment methods all follow rank-frequency power
            # laws (Zipf 1949). Uniform marginals are one of the strongest
            # statistical "this data is synthetic" tells, so when no explicit
            # probabilities are declared we default to a mild Zipf–Mandelbrot
            # law  w_k ∝ (k + q)^(−s)  with the rank order shuffled
            # deterministically per column (the dominant category shouldn't
            # always be the first one listed). Declared probabilities always
            # win; ``sampling="uniform"`` opts out; legacy ``sampling="zipf"``
            # keeps its documented listed-order behaviour.
            if probabilities is None and len(choices) > 1:
                if sampling == "zipf":
                    exponent = float(params.get("zipf_exponent", 1.2))
                    ranks = np.arange(1, len(choices) + 1, dtype=float)
                    weights = 1.0 / np.power(ranks, exponent)
                    probabilities = weights / weights.sum()
                elif sampling == "auto":
                    s = float(params.get("zipf_exponent", 0.85))
                    q = float(params.get("zipf_offset", 2.0))
                    ranks = np.arange(1, len(choices) + 1, dtype=float)
                    weights = np.power(ranks + q, -s)
                    perm_seed = zlib.crc32(
                        f"{table_name}.{column.name}".encode()
                    ) ^ (self.config.seed or 0)
                    perm = np.random.default_rng(perm_seed).permutation(len(choices))
                    probabilities = weights[perm] / weights.sum()

            if probabilities is not None:
                if len(probabilities) != len(choices):
                    probabilities = None
                else:
                    probabilities = np.array(probabilities, dtype=float)
                    prob_sum = probabilities.sum()
                    probabilities = probabilities / prob_sum if prob_sum > 0 else None

            values = self.rng.choice(choices, size=size, p=probabilities)
            return values

        # INTEGER
        elif column.type == "int":
            # Treat primary-key style columns as stable unique sequences.
            if column.name == "id":
                pool_key = f"{table_name}.{column.name}"
                start = params.get("min", 1)
                current = self._sequence_counters.get(pool_key, start)
                values = np.arange(current, current + size)
                self._sequence_counters[pool_key] = current + size
                return values.astype(int)

            # Handle unique integer generation
            if column.unique:
                pool_key = f"{table_name}.{column.name}"

                # Verify we aren't asking for more uniques than possible
                low = params.get("min", 0)
                high = params.get("max", 1000)
                total_needed_for_table = self.config.get_table(table_name).row_count

                if pool_key not in self._unique_pools:
                    # Check range capacity. The inclusive range [low, high] holds
                    # (high - low + 1) distinct integers.
                    if (high - low + 1) < total_needed_for_table:
                        # A default range is sized to the table silently; a
                        # declared one only reaches here with strict=False.
                        if "max" in params:
                            warn(f"Range {high-low+1} too small for unique column "
                                 f"{column.name} (needs {total_needed_for_table}). "
                                 f"Extending max.", ConformanceWarning)
                        high = low + total_needed_for_table + 100

                    range_size = high - low + 1
                    needed = total_needed_for_table + 1000
                    if range_size > max(4 * needed, 1_000_000):
                        # Sparse range: sample only what the table needs.
                        # A full permutation of e.g. a 500M-wide id space
                        # allocates ~4GB to draw a few thousand values.
                        pool = self._sample_unique_ints(low, high, needed)
                    else:
                        # Dense range: full permutation over [low, high].
                        pool = np.arange(low, high + 1)
                        self.rng.shuffle(pool)
                    self._unique_pools[pool_key] = pool
                    self._unique_counters[pool_key] = 0

                # Fetch chunk — auto-extend pool if exhausted (e.g. multi-batch curves)
                current_idx = self._unique_counters[pool_key]
                if current_idx + size > len(self._unique_pools[pool_key]):
                    # Grow by another block the same size as the original pool
                    existing_max = self._unique_pools[pool_key].max()
                    extension = np.arange(existing_max + 1, existing_max + 1 + size + 1000)
                    self.rng.shuffle(extension)
                    self._unique_pools[pool_key] = np.concatenate(
                        [self._unique_pools[pool_key], extension]
                    )

                values = self._unique_pools[pool_key][current_idx : current_idx + size]
                self._unique_counters[pool_key] += size
                return values.astype(int)

            # Statistical priors knowledge base for int columns (age pyramid,
            # mostly-1 order quantities, NPS promoter skew). Fires only when
            # the user declared no shape; declared bounds still clip.
            if (
                params.get("_distribution_is_default")
                and not any(k in params for k in ("mean", "std", "mu", "sigma", "choices"))
            ):
                from misata.profiles import sample_semantic
                _prior = sample_semantic(column.name, params, self.rng, size, locale=self.locale)
                if _prior is not None:
                    return np.round(_prior).astype(int)

            distribution = params.get("distribution", "normal")
            # When no explicit distribution is specified but min/max are present
            # (and no mean/mu), default to uniform instead of normal so that
            # reference ID columns (parent_comment_id, followee_id, etc.) span
            # their full declared range rather than clustering around mean=100.
            if distribution == "normal" and "mean" not in params and "min" in params:
                distribution = "uniform"

            # Handle categorical distribution (fixed choices)
            if distribution == "categorical" or "choices" in params:
                choices = params.get("choices", [1, 2, 3, 4, 5])
                probabilities = params.get("probabilities", None)
                if probabilities is not None:
                    probabilities = np.array(probabilities)
                    probabilities = probabilities / probabilities.sum()
                values = self.rng.choice(choices, size=size, p=probabilities)
                return np.array(values).astype(int)
            elif distribution == "normal":
                mean = params.get("mean", 100)
                # Std scales with the mean when unspecified: a fixed 20 makes
                # large-mean int columns visually constant, and for small means
                # drives counts deeply negative (mean=2 would give about 45%
                # negative rows). A count-scale std keeps the spread sane.
                if "std" in params:
                    std = params["std"]
                elif isinstance(mean, (int, float)) and abs(float(mean)) > 80:
                    std = abs(float(mean)) * 0.25
                elif isinstance(mean, (int, float)) and abs(float(mean)) <= 20:
                    # Poisson-like: spread grows with sqrt of the mean, so a
                    # small count stays a small count.
                    std = max(1.0, abs(float(mean)) ** 0.5)
                else:
                    std = 20
                values = self.rng.normal(mean, std, size=size).astype(int)
                # A column with no declared negative floor that reads as a
                # count/quantity must never go below zero.
                _declared_min = params.get("min")
                if _declared_min is not None:
                    values = np.maximum(values, int(_declared_min))
                elif _is_count_name(column.name):
                    values = np.maximum(values, 0)
            elif distribution in ("lognormal", "log_normal"):
                # mu/sigma are in log-space; alternatively accept mean/std and convert
                if "mu" in params or "sigma" in params:
                    mu = params.get("mu", 4.5)
                    sigma = params.get("sigma", 0.8)
                else:
                    mean = float(params.get("mean", 100))
                    std = float(params.get("std", 50))
                    mu, sigma = _lognormal_mu_sigma(mean, std, params.get("min"))
                values = self.rng.lognormal(mu, sigma, size=size).astype(int)
            elif distribution in ("power_law", "pareto", "zipf"):
                # "zipf" is accepted as an alias (its shape param is "a"); mapped
                # onto the same Pareto sampler so a heavy-tail request never
                # silently degrades to uniform noise.
                alpha = float(params.get("alpha", params.get("a", 1.5)))
                scale = float(params.get("scale", params.get("min", 1)))
                # Pareto: X = scale / U^(1/alpha), U ~ Uniform(0,1)
                u = self.rng.uniform(0, 1, size=size)
                values = (scale / np.power(u, 1.0 / alpha)).astype(int)
            elif distribution == "uniform":
                low = params.get("min", 0)
                high = params.get("max", 1000)
                # endpoint=True: an integer column declared max=N must be able to
                # produce N (a 1..5 rating must reach 5; a 0..1 flag must reach 1).
                values = self.rng.integers(low, high, size=size, endpoint=True)
            elif distribution == "poisson":
                lam = params.get("lambda", 10)
                values = self.rng.poisson(lam, size=size)
            elif distribution == "binomial":
                n = int(params.get("n", 10))
                p = float(params.get("p", 0.5))
                values = self.rng.binomial(n, p, size=size)
            elif distribution == "exponential":
                scale = float(params.get("scale", 1.0))
                values = np.round(self.rng.exponential(scale, size=size)).astype(int)
            elif distribution == "gamma":
                values = np.round(self.rng.gamma(float(params.get("shape", 2.0)),
                                                 float(params.get("scale", 1.0)),
                                                 size=size)).astype(int)
            elif distribution == "beta":
                a = float(params.get("a", 2.0))
                b = float(params.get("b", 5.0))
                low = float(params.get("min", 0.0))
                high = float(params.get("max", 1.0))
                values = np.round(self.rng.beta(a, b, size=size) * (high - low) + low).astype(int)
            elif distribution == "empirical":
                # Inverse-CDF sampling from stored quantiles — reproduces any
                # marginal shape (used by mimic when no parametric fit is good).
                q = params.get("quantiles") or []
                if len(q) >= 2:
                    qs = np.linspace(0.0, 1.0, len(q))
                    u = self.rng.uniform(0, 1, size=size)
                    values = np.round(np.interp(u, qs, np.asarray(q, dtype=float))).astype(int)
                else:
                    low = params.get("min", 0)
                    high = params.get("max", 1000)
                    values = self.rng.integers(low, high, size=size, endpoint=True)
            else:
                low = params.get("min", 0)
                high = params.get("max", 1000)
                values = self.rng.integers(low, high, size=size, endpoint=True)

            if "min" in params:
                values = np.maximum(values, params["min"])
            if "max" in params:
                values = np.minimum(values, params["max"])

            return self._quantize_numeric(values, table_name, column, params)

        # FLOAT
        elif column.type == "float":
            # Derive float from days between a date column and today (e.g. tenure_years)
            if "date_diff_to" in params and table_data is not None:
                ref_col = params["date_diff_to"]
                if ref_col in table_data.columns:
                    ref_dates = pd.to_datetime(table_data[ref_col], errors="coerce")
                    today = pd.Timestamp.now().normalize()
                    diff_years = (today - ref_dates).dt.days / 365.25
                    decimals = params.get("decimals", 1)
                    max_val = float(params.get("max", 50.0))
                    return np.round(diff_years.clip(0, max_val).values, decimals)

            distribution = params.get("distribution", "normal")

            # ------ @parent in distribution.mean / distribution.std ------
            # Allows child column distributions to be anchored to a parent
            # entity value via a formula reference:
            #   mean: {formula: "@patients.hba1c_baseline"}
            #   std:  {formula: "@patients.hba1c_sd"}
            # Resolves the FK → parent lookup per-row and uses per-row arrays
            # as the mean/std for vectorised sampling.
            def _resolve_dist_param(param_val, default):
                """Return a scalar or per-row array for mean/std params."""
                if not isinstance(param_val, dict) or "formula" not in param_val:
                    return param_val if param_val is not None else default
                formula = str(param_val["formula"]).strip()
                if not formula.startswith("@") or table_data is None or table_data.empty:
                    return default
                # Parse "@table.column"
                ref = formula[1:]
                if "." not in ref:
                    return default
                ref_table, ref_col = ref.split(".", 1)
                # Find FK from this child table to ref_table
                rel = next(
                    (r for r in self.config.relationships
                     if r.child_table == table_name and r.parent_table == ref_table),
                    None,
                )
                if rel is None or rel.child_key not in table_data.columns:
                    return default
                parent_df = self.context.get(ref_table)
                if parent_df is None or ref_col not in parent_df.columns:
                    return default
                pk = rel.parent_key
                fk_vals = table_data[rel.child_key].values
                parent_map = parent_df.set_index(pk)[ref_col]
                per_row = parent_map.reindex(fk_vals).values.astype(float)
                return per_row

            # Default mean/std must respect declared bounds. A fixed N(100, 20)
            # clipped to a narrow [min, max] collapses the column to a constant
            # (min 0, max 5 gives every value 5.0), and the tied values break
            # declared correlations.
            _lo, _hi = params.get("min"), params.get("max")
            # Suffix scale priors: a *_multiplier defaults near 1.5, never the
            # generic N(100, 20), which would read as a multiplier of 73 to 102.
            # Applied only when nothing explicit was declared.
            _cname = column.name.lower()
            if not any(k in params for k in ("mean", "std", "min", "max", "mu", "sigma", "choices")):
                if _cname.endswith(("_multiplier", "_factor", "_coefficient")) or _cname == "multiplier":
                    params = {**params, "min": 0.8, "max": 3.5}
                elif (_cname.endswith(("_percent", "_pct", "_percentage"))
                      or _cname in ("percent", "percentage")):
                    # "percent" means out of 100, so a discount_percent stays
                    # inside 0 to 100.
                    params = {**params, "min": 0.0, "max": 100.0}
                elif _cname.endswith(("_rate", "_ratio", "_share", "_fraction", "_probability")):
                    params = {**params, "min": 0.0, "max": 1.0}
                elif _cname.endswith("_rating") or _cname == "rating":
                    params = {**params, "min": 1.0, "max": 5.0}
                _lo, _hi = params.get("min"), params.get("max")

            # Capsule price bands beat the generic price prior: a price tied
            # to the row's category draws inside that category's band, so
            # honey is never $500. Explicit user shapes still win.
            if (
                params.get("_distribution_is_default")
                and not any(k in params for k in ("mean", "std", "mu", "sigma", "choices"))
            ):
                _banded = self._capsule_price_band_for_column(
                    column.name, table_data, size, params)
                if _banded is not None:
                    return _banded

            # Statistical priors knowledge base: a recognised column name draws
            # its real-world shape (J-shaped ratings, lognormal salaries, .99
            # retail prices, mostly-1 order quantities) whenever the user
            # declared no shape of their own. Declared bounds still clip.
            if (
                params.get("_distribution_is_default")
                and not any(k in params for k in ("mean", "std", "mu", "sigma", "choices"))
            ):
                from misata.profiles import sample_semantic
                _prior = sample_semantic(column.name, params, self.rng, size, locale=self.locale)
                if _prior is not None:
                    return _prior.astype(float)

            # Monetary columns are right-skewed in reality. When the user gave
            # only bounds (default distribution, no shape params), draw a skewed
            # value instead of a symmetric bell. Respects an explicit
            # distribution/mean/std/mu/sigma if the user set one.
            if (
                params.get("_distribution_is_default")
                and not any(k in params for k in ("mean", "std", "mu", "sigma", "choices"))
                and _is_monetary_name(_cname)
                and isinstance(_lo, (int, float)) and isinstance(_hi, (int, float))
                and float(_hi) > float(_lo)
            ):
                vals = _draw_right_skewed(self.rng, float(_lo), float(_hi), size)
                decimals = params.get("decimals", 2)
                return np.round(vals, decimals)
            _has_bounds = (
                isinstance(_lo, (int, float))
                and isinstance(_hi, (int, float))
                and float(_hi) > float(_lo)
            )
            _raw_mean = params.get("mean")
            if (
                distribution == "normal"
                and _raw_mean is None
                and "std" not in params
                and _has_bounds
            ):
                _default_mean = (float(_lo) + float(_hi)) / 2.0
                _default_std = (float(_hi) - float(_lo)) / 6.0
            elif (
                distribution == "normal"
                and isinstance(_raw_mean, (int, float))
                and "std" not in params
            ):
                # Std must scale with the declared mean. A fixed default of 20
                # would make a mean=80000 column visually constant (±0.06%
                # spread) and correlation-dead. Bounds, when present, cap the
                # spread.
                _default_mean = float(_raw_mean)
                if _has_bounds:
                    _default_std = (float(_hi) - float(_lo)) / 6.0
                else:
                    _default_std = max(abs(_default_mean) * 0.25, 1e-9) or 20.0
            else:
                _default_mean, _default_std = 100.0, 20.0
            mean_param = _resolve_dist_param(params.get("mean"), _default_mean)
            std_param  = _resolve_dist_param(params.get("std"),  _default_std)
            # ------ end @parent resolution ------

            if distribution == "categorical" or "choices" in params:
                choices = params.get("choices", [1.0, 2.0, 3.0])
                probabilities = params.get("probabilities", None)
                if probabilities is not None:
                    probabilities = np.array(probabilities)
                    probabilities = probabilities / probabilities.sum()
                values = self.rng.choice(choices, size=size, p=probabilities)
                return np.array(values).astype(float)
            elif distribution == "normal":
                mean = mean_param if not isinstance(mean_param, (int, float)) else float(mean_param)
                std  = std_param  if not isinstance(std_param,  (int, float)) else float(std_param)
                # Per-row mean/std: sample element-wise
                if isinstance(mean, np.ndarray) or isinstance(std, np.ndarray):
                    mean_arr = np.broadcast_to(np.asarray(mean, dtype=float), (size,))
                    std_arr  = np.broadcast_to(np.asarray(std,  dtype=float), (size,))
                    std_arr  = np.abs(std_arr)
                    values = mean_arr + std_arr * self.rng.standard_normal(size)
                else:
                    values = self.rng.normal(mean, std, size=size)
            elif distribution in ("lognormal", "log_normal"):
                if "mu" in params or "sigma" in params:
                    mu = float(params.get("mu", 4.5))
                    sigma = float(params.get("sigma", 0.8))
                else:
                    mean = float(params.get("mean", 100.0))
                    std = float(params.get("std", 50.0))
                    mu, sigma = _lognormal_mu_sigma(mean, std, params.get("min"))
                values = self.rng.lognormal(mu, sigma, size=size)
            elif distribution in ("power_law", "pareto", "zipf"):
                alpha = float(params.get("alpha", params.get("a", 1.5)))
                scale = float(params.get("scale", params.get("min", 1.0)))
                u = self.rng.uniform(0, 1, size=size)
                values = scale / np.power(u, 1.0 / alpha)
            elif distribution == "uniform":
                low = params.get("min", 0.0)
                high = params.get("max", 1000.0)
                values = self.rng.uniform(low, high, size=size)
            elif distribution == "exponential":
                scale = params.get("scale", 1.0)
                values = self.rng.exponential(scale, size=size)
            elif distribution == "gamma":
                values = self.rng.gamma(float(params.get("shape", 2.0)),
                                        float(params.get("scale", 1.0)), size=size)
            elif distribution == "beta":
                a = float(params.get("a", 2.0))
                b = float(params.get("b", 5.0))
                low = float(params.get("min", 0.0))
                high = float(params.get("max", 1.0))
                values = self.rng.beta(a, b, size=size) * (high - low) + low
            elif distribution == "empirical":
                # Inverse-CDF sampling from stored quantiles — reproduces any
                # marginal shape (used by mimic when no parametric fit is good).
                q = params.get("quantiles") or []
                if len(q) >= 2:
                    qs = np.linspace(0.0, 1.0, len(q))
                    u = self.rng.uniform(0, 1, size=size)
                    values = np.interp(u, qs, np.asarray(q, dtype=float))
                else:
                    low = params.get("min", 0.0)
                    high = params.get("max", 1000.0)
                    values = self.rng.uniform(low, high, size=size)
            else:
                low = params.get("min", 0.0)
                high = params.get("max", 1000.0)
                values = self.rng.uniform(low, high, size=size)

            if "min" in params:
                values = np.maximum(values, params["min"])
            if "max" in params:
                values = np.minimum(values, params["max"])

            # Zero inflation: a fraction of rows are *structural* zeros, applied AFTER the
            # min clamp so a structural 0 is not lifted to `min`. Real monetary/usage columns
            # often have a spike at 0 (free-tier MRR, no-spend months, dormant accounts) on
            # top of a positive continuous tail — a uniformly-positive column reads as fake.
            zi = params.get("zero_inflate")
            if zi:
                p_zero = float(zi if isinstance(zi, (int, float)) else zi.get("p", 0.0))
                if 0.0 < p_zero < 1.0:
                    zero_mask = self.rng.random(size) < p_zero
                    values = np.where(zero_mask, 0.0, values)

            if "decimals" in params:
                values = np.round(values, params["decimals"])

            return self._quantize_numeric(values, table_name, column, params)

        # DATE
        elif column.type == "date":
            derived = self._after_column_times(params, table_data, size, table_name,
                                               column, date_only=True)
            if derived is not None:
                return derived

            derived = self._parent_relative_times(params, table_data, size, table_name, column,
                                                  date_only=True)
            if derived is not None:
                return derived

            # Level-2 curve inheritance: ``inherits_curve_from: "parent_table.time_col"``
            # samples dates from the parent table's temporal density, so child row
            # timestamps cluster around the same periods as their parent rows.
            inherits_from = params.get("inherits_curve_from")
            if inherits_from:
                density_map = resolve_inherits_curve_from(inherits_from, self._parent_temporal_density)
                if density_map is not None:
                    start = pd.to_datetime(params.get("start", "2020-01-01"))
                    end = pd.to_datetime(params.get("end", "2024-12-31"))
                    inherited_dates = density_map.sample_dates(size, self.rng, start=start, end=end)
                    if len(inherited_dates) == size:
                        values = pd.to_datetime(inherited_dates)
                        # column.type == "date": a calendar day, not a
                        # timestamp, regardless of the parent's own density.
                        return pd.DatetimeIndex(values).normalize()

            start = pd.to_datetime(params.get("start", "2020-01-01"))
            end = pd.to_datetime(params.get("end", "2024-12-31"))

            start_int, end_int = _datetime_range_ns(start, end)
            random_ints = self.rng.integers(start_int, end_int, size=size)
            values = pd.to_datetime(random_ints)

            # This is the "date" branch, not "datetime": time-of-day shaping
            # (appointments on 15-minute grids, signups in waking hours) is for
            # genuine timestamps. A loan origination date reading
            # "2025-09-12 08:16:54" gives a synthetic file away, so normalize()
            # truncates to midnight, matching what "date" means everywhere else
            # in the schema. Activity dates still get the weekly rhythm their
            # semantics imply.
            return self._shape_activity_times(
                pd.DatetimeIndex(values).normalize(), table_name, column,
                start, end, date_only=True)

        # FOREIGN KEY
        elif column.type == "foreign_key":
            relationship = None
            for rel in self.config.relationships:
                if rel.child_table == table_name and rel.child_key == column.name:
                    relationship = rel
                    break

            if relationship is None:
                warn(
                    f"No relationship defined for foreign key '{column.name}' "
                    f"in table '{table_name}'. Generating sequential IDs instead.",
                    ConformanceWarning,
                )
                values = self.rng.integers(1, max(size // 10, 100), size=size)
                return values

            # Self-referential FK (employees.manager_id → employees.id):
            # sample from rows that actually exist — earlier batches via
            # context plus PKs generated earlier in this batch — and never
            # let a row reference itself.
            if relationship.parent_table == table_name:
                if relationship.first_child:
                    raise self._first_child_unplaced(relationship, table_name)
                return self._generate_self_referential_fk(relationship, table_data, size)

            # Check context instead of data
            if relationship.parent_table not in self.context:
                warn(
                    f"Parent table '{relationship.parent_table}' not yet generated for "
                    f"foreign key '{column.name}'. Generating sequential IDs instead.",
                    ConformanceWarning,
                )
                values = self.rng.integers(1, max(size // 10, 100), size=size)
                return values

            parent_ids = self._get_parent_ids(relationship)

            if len(parent_ids) == 0:
                # The parent has no rows to reference (e.g. a 0-row parent). Emit
                # NULL foreign keys rather than fabricating orphan IDs — preserving
                # the engine's referential-integrity guarantee.
                warn(
                    f"Parent table '{relationship.parent_table}' has no rows; foreign key "
                    f"'{column.name}' in '{table_name}' will be null (nothing to reference).",
                    ConformanceWarning,
                )
                return np.array([None] * size, dtype=object)

            # A unique foreign key is one-to-one with its parent, so it must be
            # drawn without replacement. This outranks every weighting strategy
            # below: a popularity weight that picks the same parent twice
            # violates the column's own uniqueness, and the database rejects the
            # insert. Supabase's `profiles.id -> auth.users.id` is the canonical
            # shape, where the FK column IS the primary key.
            if column.unique:
                if relationship.first_child:
                    raise self._first_child_unplaced(relationship, table_name)
                return self._unique_fk(table_name, column.name, relationship, parent_ids, size)

            # Partition isolation outranks everything, including temporal
            # eligibility, which it composes with rather than replaces: a
            # parent that existed at the right time but belongs to another
            # tenant is a data leak, not a near miss.
            partitioned = self._partitioned_fk(
                relationship, table_data, parent_ids, size)
            if partitioned is not None:
                values, elig, part = partitioned
                values = self._ensure_min_children(
                    values, parent_ids, relationship,
                    eligibility=elig, partition=part)
                return self._place_first_children(table_name, relationship, values, elig)

            # Fan-out is popularity-weighted unless the column opts out with
            # ``sampling="uniform"``; see _fk_popularity_weights.
            sampling = params.get("sampling", "auto")
            popularity = (None if sampling == "uniform" else
                          self._fk_popularity_weights(
                              relationship, parent_ids, sampling, params))
            # Temporal eligibility outranks every other sampling strategy,
            # because a popularity weight that picks a product which did not
            # exist yet is still wrong; popularity then weights the parents
            # that did. Declared, so it costs nothing when the schema does not
            # ask for it.
            eligible = self._temporal_eligible_fk(
                relationship, table_data, parent_ids, size, popularity)
            if eligible is not None:
                values, elig = eligible
                values = self._ensure_min_children(
                    values, parent_ids, relationship, eligibility=elig)
                return self._place_first_children(table_name, relationship, values, elig)
            if relationship.first_child:
                raise self._first_child_unplaced(relationship, table_name)
            if popularity is not None and relationship.parent_table not in \
                    self._parent_temporal_density:
                probabilities = popularity / popularity.sum()
                values = self.rng.choice(parent_ids, size=size, p=probabilities)
            else:
                # Level-1 temporal FK weighting: a parent generated with an exact
                # OutcomeCurve is non-uniform in time. Weighting FK selection by the
                # parent row's temporal density makes child rows cluster around the
                # same periods as their parents.
                density_map = self._parent_temporal_density.get(relationship.parent_table)
                if density_map is not None and relationship.parent_table in self.context:
                    parent_ctx = self.context[relationship.parent_table]
                    if density_map.time_column in parent_ctx.columns:
                        # Compute per-row weights aligned with parent_ids
                        pk_col = relationship.parent_key
                        if pk_col in parent_ctx.columns:
                            try:
                                pk_to_idx = {pk: i for i, pk in enumerate(parent_ctx[pk_col].values)}
                                id_indices = np.array([pk_to_idx.get(pid, -1) for pid in parent_ids])
                                valid_mask = id_indices >= 0
                                if valid_mask.any():
                                    all_weights = density_map.compute_fk_weights(parent_ctx)
                                    row_weights = np.ones(len(parent_ids), dtype=float)
                                    row_weights[valid_mask] = all_weights[id_indices[valid_mask]]
                                    if popularity is not None:
                                        row_weights = row_weights * popularity
                                    probabilities = row_weights / row_weights.sum()
                                    values = self.rng.choice(parent_ids, size=size, p=probabilities)
                                    return self._ensure_min_children(
                                        values, parent_ids, relationship)
                            except Exception:  # noqa: BLE001 - falls through to popularity sampling
                                pass
                if popularity is not None:
                    values = self.rng.choice(parent_ids, size=size,
                                             p=popularity / popularity.sum())
                else:
                    values = self.rng.choice(parent_ids, size=size)
            return self._ensure_min_children(values, parent_ids, relationship)

        # UUID
        elif column.type == "uuid":
            import uuid as _uuid
            if column.unique:
                return self._generate_unique_text("uuid", size)
            return np.array([str(_uuid.UUID(bytes=self.rng.bytes(16), version=4)) for _ in range(size)])

        # JSON objects and arrays, built from declared fields and items. Each
        # field is generated through generate_column, so an `email` field is a
        # real email and a `city` field a real city; nesting recurses.
        elif column.type in ("json", "array"):
            values = self._generate_nested(table_name, column, size, table_data)
            import json as _json
            return np.array([_json.dumps(v, separators=(",", ":"), ensure_ascii=False,
                                         default=str) for v in values], dtype=object)

        # TEXT
        elif column.type == "text":
            text_type = params.get("text_type", "sentence")
            _explicit_semantic = (getattr(column, "semantic", None)
                                  or params.get("semantic"))
            declared = (_explicit_semantic
                        or params.get("text_type") or params.get("subtype"))
            if text_type == "uuid" or declared == "uuid":
                import uuid as _uuid
                if column.unique:
                    return self._generate_unique_text("uuid", size)
                return np.array([str(_uuid.UUID(bytes=self.rng.bytes(16), version=4)) for _ in range(size)])
            if text_type == "json" or declared == "json":
                if column.unique:
                    return np.array([f'{{"id": {i+1}, "status": "active"}}' for i in range(size)])
                return np.array(['{"status": "active", "source": "system"}' for _ in range(size)])
            # Lookup-table label columns resolve against reference pools FIRST,
            # unconditionally — no downstream path may fill surge_event_types.
            # event_type with business sentences.
            if "text_type" not in params:
                _ref_vals = self.realistic_text._reference_table_labels(
                    column.name, table_name, size
                )
                if _ref_vals is not None:
                    return _ref_vals
            # Conditional capsule vocab first: a brand→model map beats the
            # flat pool because it keeps each row's pair coherent.
            _cond = self._capsule_conditional_for_column(column.name, table_data, size)
            if _cond is not None:
                return _cond
            # User capsule vocabularies keyed by this column's name take top
            # priority: a capsule that defines "species" drives any species
            # column. Built-in fallback vocab (misata-defaults) never
            # short-circuits here.
            capsule_vocab = self._capsule_vocab_for_column(column.name)
            if capsule_vocab is not None:
                return self.rng.choice(capsule_vocab, size=size)
            # Pattern-based codes (SKUs, reference numbers, ticket ids):
            # ``pattern: "REC-\\d{5}"`` expands via the locale-pack pattern
            # syntax (\d, [A-Z], [a-z], literals, {n} repeats). A list draws
            # one pattern per row, optionally weighted by ``pattern_weights``;
            # this is how mimic reproduces columns whose codes come in several
            # shapes (Titanic tickets: "A/5 21171" next to "349207").
            if "pattern" in params:
                # Guard against unsupported regex syntax: the expander handles
                # \d, #, ?, [..], {n} and literals. An LLM-emitted pattern like
                # "Et+( Sj+){1,2}" would otherwise leak raw into every row, giving
                # merchants names that look like regexes. If a test expansion still looks like a regex, drop the
                # pattern and fall through to the semantic path, which knows
                # what a merchant_name should be.
                def _leaks(expanded: str) -> bool:
                    return bool(re.search(r"[+*|(){}\\]|\[|\]", expanded))

                pats = params["pattern"]
                if isinstance(pats, (list, tuple)):
                    pats = [str(p) for p in pats if str(p)] or [""]
                    weights = params.get("pattern_weights")
                    w = None
                    if weights is not None and len(weights) == len(pats):
                        arr = np.asarray(weights, dtype=float)
                        if arr.sum() > 0:
                            w = arr / arr.sum()
                    if any(_leaks(self.realistic_text._expand_pattern(p)) for p in pats):
                        warn(
                            f"Column '{column.name}': pattern uses unsupported "
                            f"regex syntax; ignoring it and using semantic "
                            f"generation instead.",
                            ConformanceWarning,
                        )
                    else:
                        idx = self.rng.choice(len(pats), size=size, p=w)
                        return np.array([
                            self.realistic_text._expand_pattern(pats[i]) for i in idx
                        ])
                else:
                    _sample = self.realistic_text._expand_pattern(str(pats))
                    if _leaks(_sample):
                        warn(
                            f"Column '{column.name}': pattern "
                            f"{str(pats)[:40]!r} uses unsupported regex "
                            f"syntax; ignoring it and using semantic "
                            f"generation instead.",
                            ConformanceWarning,
                        )
                    else:
                        return np.array([
                            self.realistic_text._expand_pattern(str(pats))
                            for _ in range(size)
                        ])
            text_strategy = self._text_strategy_for(table_name, column.name)
            # For unique text columns, generate exactly `size` distinct values.
            # A column the semantic layer recognises (sku, label, a region's
            # name) is generated by that layer instead and made unique at the
            # end of the table; sending it to the unique fallback filled
            # UNIQUE sku columns with sentences.
            if column.unique:
                _spec = self.realistic_text._infer_semantic(column.name, table_name)
                _own_unique = text_type in ("uuid", "json", "email", "url", "phone", "address")
                _recognised = (_spec not in (None, "", "sentence", "name", "notes")
                               or bool(text_strategy))
                if _own_unique or not _recognised:
                    return self._generate_unique_text(text_type, size)
            
            # Smart value generation - check for domain-specific content
            smart_generate = params.get("smart_generate", False) or self.smart_mode
            if smart_generate:
                # Lookup-table label columns resolve against the reference
                # pools FIRST — the legacy text path must never fill a
                # surge_event_types.event_type with business sentences.
                _ref_vals = self.realistic_text._reference_table_labels(
                    column.name, table_name, size
                )
                if _ref_vals is not None:
                    return _ref_vals
                smart_gen = self._get_smart_gen()
                # Specific semantic routes (blood_type, lab_test, department,
                # medication, …) must beat the generic smart-pool layer — a
                # hospital's departments are Cardiology/Oncology, not the
                # office pool the generic layer serves.
                _specific = self.realistic_text._infer_semantic(column.name, table_name)
                if _specific not in (None, "", "name", "category_label", "sentence"):
                    smart_gen = None
                if smart_gen:
                    # Check for explicit domain hint or auto-detect
                    domain_hint = params.get("domain_hint")
                    context = params.get("context", "")
                    
                    # Create cache key for this column's pool
                    pool_key = f"{table_name}.{column.name}"
                    
                    if pool_key not in self._smart_pools:
                        pool = smart_gen.get_pool(
                            column_name=column.name,
                            table_name=table_name,
                            domain_hint=domain_hint,
                            context=context,
                            size=100,
                            use_llm=self.use_llm,
                        )
                        if pool:
                            self._smart_pools[pool_key] = np.array(pool)
                    
                    if pool_key in self._smart_pools:
                        pool = self._smart_pools[pool_key]
                        values = self.rng.choice(pool, size=size)
                        return values

            # Map simulator text_type → RealisticTextGenerator semantic types.
            # RealisticTextGenerator uses the domain capsule (vocab seeds +
            # Kaggle-enriched asset store) so these paths get real, diverse,
            # domain-appropriate values automatically.
            _REALISTIC_TYPE_MAP = {
                "name":                   "name",
                "email":                  "email",
                "company":                "company_name",
                "first_name":             "first_name",
                "last_name":              "last_name",
                "job":                    "job_title",
                "city":                   "city",
                "state":                  "state",
                "country":                "country",
                "username":               "username",
                "product_name":           "product_name",
                "description":            "product_description",
                "bio":                    "bio",
                "caption":                "caption",
                "restaurant_name":        "restaurant_name",
                "menu_item":              "menu_item",
                "comment_body":           "comment_body",
                "research_project_name":  "research_project_name",
                "latitude":               "latitude",
                "longitude":              "longitude",
                "postal_code":            "postal_code",
                "review":                 "review",
                "short_review_title":     "short_review_title",
                "support_ticket":         "support_ticket",
                "email_body":             "email_body",
                "phone":                  "phone_number",
                "phone_number":           "phone_number",
                "national_id":            "national_id",
                "ssn":                    "national_id",
                "cpf":                    "national_id",
                "aadhaar":                "national_id",
                "nid":                    "national_id",
                "ticket_subject":         "ticket_subject",
                "ticket_body":            "support_ticket",
                "resolution_notes":       "resolution_notes",
                "transaction_memo":       "transaction_memo",
                "statement_descriptor":   "transaction_memo",
                "transaction_description":"transaction_memo",
                "error_message":          "error_message",
                "log_message":            "error_message",
                "clinical_notes":         "clinical_notes",
                "chief_complaint":        "chief_complaint",
                "discharge_instructions": "discharge_instructions",
                "delivery_instructions":  "delivery_instructions",
                "return_reason":          "return_reason",
                "churn_reason":           "churn_reason",
                "audit_reason":           "audit_reason",
                "customer_feedback":      "customer_feedback",
                "feedback":               "customer_feedback",
                "notes":                  "notes",
            }
            # An explicitly declared text_type always wins; name-based
            # inference (text_strategy) only fills the gap when the schema
            # says nothing. Unknown declared types pass through as-is so the
            # full semantic vocabulary is reachable from dict schemas, not
            # just the simulator aliases.
            # `subtype` is the spelling the benchmarks and several examples
            # use. It is absent from the published JSON schema, so it is
            # accepted here as a synonym rather than left to fall through to
            # free text.
            # An explicit Column.semantic outranks everything. It is the only
            # signal here that a human actually stated, and a declaration is
            # honoured or refused, never quietly replaced by inference.
            _explicit_semantic = (getattr(column, "semantic", None)
                                  or params.get("semantic"))
            declared = (_explicit_semantic
                        or params.get("text_type") or params.get("subtype"))
            # A text_type the dict path guessed from the column name is not a
            # declaration and must not suppress domain inference.
            # Only a GUESSED text_type is discarded here. An explicit
            # Column.semantic is a declaration and must survive: the dict path
            # guesses text_type='name' from any column ending in _name, and
            # that guess must not take `semantic: vessel_name` with it.
            if params.get("_text_type_is_default") and not _explicit_semantic:
                declared = None
            # A "name" column on a lookup table (regions, teams, warehouses)
            # is that entity's name, not a person's: the guess from the
            # column name loses to what the table says.
            if (declared == "name" and not _explicit_semantic
                    and column.name.lower() in ("name", "label")):
                _topic = self.realistic_text._infer_semantic(column.name, table_name)
                if _topic not in (None, "", "name", "person_name", "category_label", "company_name",
                                  "product_name"):
                    declared = _topic
            _legacy_declared = declared in ("sentence", "word", "address", "phone", "url")
            if _legacy_declared:
                declared = None  # legacy free-text types: handled below
            semantic = (
                (_REALISTIC_TYPE_MAP.get(declared, declared) if declared else None)
                or text_strategy
                or _REALISTIC_TYPE_MAP.get(text_type)
            )
            # When no text_type was declared and the semantic map didn't fire,
            # try column-name inference so columns like "industry", "event_name",
            # "sector" get category labels instead of falling to business-note sentences.
            # "description" is _infer_semantic's own catch-all — skip it here so
            # truly generic columns (notes, feedback, details) stay on the sentence path.
            if not declared and not _legacy_declared and not semantic:
                _name_inferred = self.realistic_text._infer_semantic(column.name, table_name)
                if _name_inferred and _name_inferred != "description":
                    semantic = _name_inferred
            # Route to RealisticTextGenerator for known types OR any unrecognised
            # type that is not a legacy free-text type (sentence, word, etc.)
            _LEGACY_ONLY = {"sentence", "word", "address", "phone", "url"}
            if semantic or text_type not in _LEGACY_ONLY:
                self.realistic_text.parent_context = self._parent_text_context(
                    table_name, table_data, size)
                try:
                    return self.realistic_text.generate(
                        column_name=column.name,
                        table_name=table_name,
                        size=size,
                        semantic_type=semantic,  # None → _infer_semantic uses column name
                        table_data=table_data,
                        semantic_declared=bool(declared),
                    )
                finally:
                    self.realistic_text.parent_context = None

            # Legacy pool sampler for free-text types (sentence, word, address, phone, url)
            _pool_size = min(max(size * 5, 200), self.TEXT_POOL_SIZE)
            _lf = self._locale_faker
            _addr_fn = (_lf.address if _lf else None) or self.text_gen.full_address
            _phone_fn = (_lf.phone_number if _lf else None) or self.text_gen.phone_number
            # "sentence" is free-text notes from the seeded business-note
            # grammar, which composes thousands of distinct human-looking
            # sentences.
            _note_fn = lambda: str(self.realistic_text.microtext.notes(1)[0])  # noqa: E731
            _LEGACY_GEN_MAP = {
                "sentence": (_note_fn,               "text_sentence"),
                "word":     (self.text_gen.word,     "text_word"),
                "address":  (_addr_fn,               f"text_address_{self.locale}"),
                "phone":    (_phone_fn,               f"text_phone_{self.locale}"),
                "url":      (self.text_gen.url,       "text_url"),
            }
            gen_fn, pool_key = _LEGACY_GEN_MAP.get(text_type, (_note_fn, "text_sentence"))
            if gen_fn is _note_fn:
                # Free-text fallback: the notes grammar, drawn per row rather
                # than from a fixed pool that repeats once the table outgrows it.
                from misata import textkit
                return textkit.render("note", self.rng, size)
            if pool_key not in self._text_pools:
                self._text_pools[pool_key] = np.array([gen_fn() for _ in range(_pool_size)])
            elif len(self._text_pools[pool_key]) < size:
                extra = [gen_fn() for _ in range(_pool_size - len(self._text_pools[pool_key]))]
                self._text_pools[pool_key] = np.concatenate([self._text_pools[pool_key], extra])
            values = self.rng.choice(self._text_pools[pool_key], size=size)
            return values

        # BOOLEAN
        elif column.type == "boolean":
            probability = params.get("probability")
            if probability is None:
                probability = _boolean_base_rate(column.name)
            values = self.rng.random(size) < probability
            return values

        # TIME
        elif column.type == "time":
            # Generate random times as HH:MM:SS strings
            start_hour = params.get("start_hour", 0)
            end_hour = params.get("end_hour", 24)
            hours = self.rng.integers(start_hour, end_hour, size=size)
            minutes = self.rng.integers(0, 60, size=size)
            seconds = self.rng.integers(0, 60, size=size)
            values = np.array([f"{h:02d}:{m:02d}:{s:02d}" for h, m, s in zip(hours, minutes, seconds, strict=True)])
            return values

        # DATETIME
        elif column.type == "datetime":
            derived = self._after_column_times(params, table_data, size, table_name,
                                               column, date_only=False)
            if derived is None:
                derived = self._parent_relative_times(params, table_data, size, table_name,
                                                      column, date_only=False)
            if derived is not None:
                return derived
            start = pd.to_datetime(params.get("start", "2020-01-01"))
            end = pd.to_datetime(params.get("end", "2024-12-31"))
            start_int, end_int = _datetime_range_ns(start, end)
            random_ints = self.rng.integers(start_int, end_int, size=size)
            values = pd.to_datetime(random_ints)
            return self._shape_activity_times(
                values, table_name, column, start, end, date_only=False)

        else:
            raise ValueError(f"Unknown column type: {column.type}")

    def apply_event(self, df: pd.DataFrame, event: ScenarioEvent) -> pd.DataFrame:
        """Apply a scenario event to modify data based on conditions."""
        try:
            mask = df.eval(event.condition)
        except Exception as e:  # noqa: BLE001 - pandas eval of a user expression can raise anything
            warn(f"Failed to evaluate condition '{event.condition}' for event '{event.name}': {e}", ConformanceWarning)
            return df

        if event.modifier_type == "multiply":
            df.loc[mask, event.column] *= event.modifier_value
        elif event.modifier_type == "add":
            df.loc[mask, event.column] += event.modifier_value
        elif event.modifier_type == "set":
            df.loc[mask, event.column] = event.modifier_value
        elif event.modifier_type == "function":
            warn(f"Function modifiers not yet implemented for event '{event.name}'", ConformanceWarning)

        return df

    def propagate_event_cascade(
        self,
        all_tables: Dict[str, pd.DataFrame],
        event: ScenarioEvent,
    ) -> None:
        """Cascade an event's affected parent rows into child tables via FK relationships.

        After ``event`` is applied on ``event.table``, this method looks up the
        FK edges from that table to its children and applies the per-child column
        overrides declared in ``event.propagate_to``.

        ``all_tables`` is mutated in-place.

        Example
        -------
        A churn event sets ``users.churned = True`` for some rows.  With::

            propagate_to={"subscriptions": {"status": "cancelled"}}

        this method finds all ``subscriptions`` rows whose ``user_id`` is in the
        set of churned user IDs and sets their ``status`` to ``"cancelled"``.
        """
        if not event.propagate_to:
            return

        parent_df = all_tables.get(event.table)
        if parent_df is None:
            return

        # Identify affected parent rows
        try:
            affected_mask = parent_df.eval(event.condition)
        except Exception as e:  # noqa: BLE001 - pandas eval of a user expression can raise anything
            warn(
                f"Cascade failed: could not evaluate condition '{event.condition}' "
                f"on parent table '{event.table}': {e}",
                ConformanceWarning,
            )
            return

        for child_table_name, column_overrides in event.propagate_to.items():
            child_df = all_tables.get(child_table_name)
            if child_df is None:
                warn(
                    f"Cascade skipped: child table '{child_table_name}' not found "
                    f"(event '{event.name}'). Was it generated?",
                    ConformanceWarning,
                )
                continue

            # Find the FK relationship linking parent → child
            rel = next(
                (
                    r for r in self.config.relationships
                    if r.parent_table == event.table and r.child_table == child_table_name
                ),
                None,
            )
            if rel is None:
                warn(
                    f"Cascade skipped: no relationship from '{event.table}' to "
                    f"'{child_table_name}' found (event '{event.name}').",
                    ConformanceWarning,
                )
                continue

            affected_parent_ids = set(parent_df.loc[affected_mask, rel.parent_key].dropna())
            child_mask = child_df[rel.child_key].isin(affected_parent_ids)

            if not child_mask.any():
                continue

            for col, value in column_overrides.items():
                if col not in child_df.columns:
                    warn(
                        f"Cascade skipped column '{col}': not present in '{child_table_name}'.",
                        ConformanceWarning,
                    )
                    continue
                all_tables[child_table_name].loc[child_mask, col] = value

    def _get_exact_outcome_curves(self, table_name: str) -> List[Any]:
        """Return exact target curves that should be generated top-down."""
        if not getattr(self.config, "outcome_curves", None):
            return []

        exact_curves = []
        for curve in self.config.outcome_curves:
            if getattr(curve, "table", None) != table_name:
                continue
            if self.fact_engine.curve_has_exact_targets(curve):
                exact_curves.append(curve)
        return exact_curves

    def _generate_fact_table(
        self,
        table_name: str,
        table: Any,
        columns: List[Column],
        curves: List[Any],
    ) -> Optional[pd.DataFrame]:
        """Generate a constrained fact table from exact period targets."""
        planned_row_count = self._planned_row_count(table_name, table.row_count)
        plan_table = table.model_copy(update={"row_count": planned_row_count}) if hasattr(table, "model_copy") else table
        plan = self.fact_engine.build_plan(plan_table, columns, curves)
        if plan is None:
            warn(
                f"Exact outcome curves for table '{table_name}' are incompatible. "
                "Falling back to legacy row-wise generation.",
                ConformanceWarning,
            )
            return None
        plan.warn_if_clamped()

        column_map = {column.name: column for column in columns}

        # Precedence: an exact aggregate target always wins over the column's
        # declared min/max. When a period's target is infeasible under those
        # bounds (min·rows ≤ target ≤ max·rows fails), say so loudly instead
        # of violating the bound silently.
        for conflict in self.fact_engine.bound_conflicts(plan, column_map):
            bound_value = (
                conflict["declared_min"] if conflict["sacrificed"] == "min"
                else conflict["declared_max"]
            )
            feasible = bound_value * conflict["rows"]
            direction = "at least" if conflict["sacrificed"] == "min" else "at most"
            warn(
                f"Outcome curve on '{table_name}.{conflict['column']}', period "
                f"'{conflict['period']}': exact target {conflict['target']:,.2f} across "
                f"{conflict['rows']} rows is infeasible under the declared "
                f"{conflict['sacrificed']}={bound_value:g} (the target would need to be "
                f"{direction} {feasible:,.2f}). The aggregate target takes precedence: "
                f"per-row values will violate the declared {conflict['sacrificed']} bound. "
                f"Widen the bound, adjust the target, or tune "
                f"min/max_transactions_per_period.",
                ConformanceWarning,
            )

        df_batch = self.fact_engine.generate(plan, column_map)

        for column in self._dependency_order(self._prose_last(table_name, columns),
                                             self._eligibility_follows(table_name)):
            if column.name in df_batch.columns:
                continue
            values = self.generate_column(table_name, column, len(df_batch), df_batch)
            df_batch[column.name] = values

        df_batch = self._apply_formula_columns(df_batch, table_name)
        df_batch = self._apply_correlations(df_batch, table_name)
        df_batch = self._fix_correlated_columns(df_batch, table_name)

        constrained_columns = plan.constrained_columns
        table_events = [event for event in self.config.events if event.table == table_name]
        for event in table_events:
            if event.column in constrained_columns:
                warn(
                    f"Skipping event '{event.name}' on constrained column "
                    f"'{table_name}.{event.column}' to preserve exact targets.",
                    ConformanceWarning,
                )
                continue
            df_batch = self.apply_event(df_batch, event)

        df_batch = self.apply_constraints(df_batch, table)
        # Cross-table coherence for fact tables too: denormalized parent
        # attributes must match, and a child event cannot predate its parent.
        # The causality shift is bucket-capped above, and rebalance runs
        # after, so the declared per-period sums survive both fixes.
        df_batch = self._fix_denormalized_parent_columns(df_batch, table_name)
        df_batch = self._fix_cross_table_temporal(df_batch, table_name)
        df_batch = self._fix_self_referential_temporal(df_batch, table_name)
        df_batch = self.fact_engine.rebalance(df_batch, plan, column_map)
        df_batch = self.fact_engine.drop_internal_columns(df_batch)

        # Like the row-wise path (_generate_table_batches, below), the
        # exact-curve path applies declared null rates as its last pass, so a
        # `user_id` with null_rate=0.65 on a curve-carrying table is 65% null.
        # constrained_columns are excluded: nulling a curve-controlled column
        # would break the exact aggregate this code path exists to guarantee.
        df_batch = self._apply_null_rates(df_batch, table_name, extra_protected=set(constrained_columns))

        ordered_columns = [column.name for column in columns if column.name in df_batch.columns]
        remaining_columns = [col for col in df_batch.columns if col not in ordered_columns]
        return df_batch[ordered_columns + remaining_columns]

    def _get_formula_columns(self, table_name: str) -> set[str]:
        """Return derived formula columns that should stay protected."""
        return {
            column.name
            for column in self.config.get_columns(table_name)
            if column.distribution_params.get("formula")
        }

    def _declared_value_columns(self, table_name: str) -> set[str]:
        """Columns whose values or ordering the schema states: declared
        choices or shares, and correlation targets. Realism passes may read
        these but must not change which values they hold."""
        out = set()
        for c in self.config.get_columns(table_name):
            p = c.distribution_params or {}
            if p.get("choices") or p.get("probabilities") or p.get("values"):
                out.add(c.name)
        table = self.config.get_table(table_name)
        for spec in (getattr(table, "correlations", None) or []):
            out.update(str(spec.get(k)) for k in ("col_a", "col_b") if spec.get(k))
        return out

    def _get_protected_generation_columns(self, table_name: str, table: Any) -> set[str]:
        """Columns that coherence/workflows should avoid mutating."""
        protected = set()
        for relationship in self.config.relationships:
            if relationship.parent_table == table_name:
                protected.add(relationship.parent_key)
            if relationship.child_table == table_name:
                protected.add(relationship.child_key)

        for curve in getattr(self.config, "outcome_curves", []):
            if getattr(curve, "table", None) != table_name:
                continue
            protected.add(curve.column)
            protected.add(curve.time_column)

        for constraint in getattr(table, "constraints", []):
            protected.update(constraint.group_by)
            if constraint.column:
                protected.add(constraint.column)

        protected.update(self._get_formula_columns(table_name))

        # A column with user-declared templates or an explicit coupling is a
        # declaration, not a draw — realism passes must not regenerate it.
        for column in self.config.get_columns(table_name):
            params = column.distribution_params or {}
            if params.get("templates") or params.get("template"):
                protected.add(column.name)
            if params.get("depends_on") and params.get("mapping"):
                protected.add(column.name)
        return protected

    def _get_protected_noise_columns(self, table_name: str, table: Any) -> set[str]:
        """Columns that should not be mutated in analytics-safe noise mode."""
        protected = self._get_protected_generation_columns(table_name, table)

        for column in self.config.get_columns(table_name):
            if column.name == "id" or column.type == "foreign_key" or column.unique:
                protected.add(column.name)

        return protected

    def _resolve_noise_column_list(
        self,
        df: pd.DataFrame,
        configured_columns: Optional[List[str]],
        *,
        protected_columns: set[str],
        kind: str,
        force_resolution: bool = False,
    ) -> Optional[List[str]]:
        """Resolve explicit or default noise columns while honoring protections."""
        if configured_columns is not None:
            return [col for col in configured_columns if col in df.columns and col not in protected_columns]
        if not protected_columns and not force_resolution:
            return None

        if kind == "outlier":
            candidate_columns = df.select_dtypes(include=[np.number]).columns.tolist()
        elif kind == "typo":
            candidate_columns = df.select_dtypes(include=["object", "string"]).columns.tolist()
            candidate_columns = [
                col for col in candidate_columns
                if "id" not in col.lower() and "email" not in col.lower()
            ]
        else:
            candidate_columns = list(df.columns)

        return [col for col in candidate_columns if col not in protected_columns]

    def _resolve_noise_config(
        self,
        table_name: str,
        table: Any,
        df: pd.DataFrame,
    ) -> Optional[Dict[str, Any]]:
        """Build a safe runtime noise config for a specific table batch."""
        if not self.config.noise_config:
            return None

        raw_config = (
            self.config.noise_config.model_dump()
            if hasattr(self.config.noise_config, "model_dump")
            else dict(self.config.noise_config)
        )
        mode = raw_config.get("mode", "custom")
        if mode == "off":
            return None

        protected_columns = set(raw_config.get("protected_columns", []))
        if mode == "analytics_safe":
            protected_columns.update(self._get_protected_noise_columns(table_name, table))
            duplicate_rate = 0.0
        else:
            duplicate_rate = raw_config.get("duplicate_rate", 0.0)

        resolved = {
            "null_rate": raw_config.get("null_rate", 0.0),
            "outlier_rate": raw_config.get("outlier_rate", 0.0),
            "typo_rate": raw_config.get("typo_rate", 0.0),
            "duplicate_rate": duplicate_rate,
            "exact_duplicates": raw_config.get("exact_duplicates", True),
            "null_columns": self._resolve_noise_column_list(
                df,
                raw_config.get("null_columns"),
                protected_columns=protected_columns,
                kind="null",
                force_resolution=(mode == "analytics_safe"),
            ),
            "outlier_columns": self._resolve_noise_column_list(
                df,
                raw_config.get("outlier_columns"),
                protected_columns=protected_columns,
                kind="outlier",
                force_resolution=(mode == "analytics_safe"),
            ),
            "typo_columns": self._resolve_noise_column_list(
                df,
                raw_config.get("typo_columns"),
                protected_columns=protected_columns,
                kind="typo",
                force_resolution=(mode == "analytics_safe"),
            ),
        }

        if not any(
            resolved.get(key, 0) > 0
            for key in ["null_rate", "outlier_rate", "typo_rate", "duplicate_rate"]
        ):
            return None
        return resolved

    def _apply_configured_noise(
        self,
        df: pd.DataFrame,
        table_name: str,
        table: Any,
    ) -> pd.DataFrame:
        """Apply optional post-generation noise without contaminating context."""
        noise_config = self._resolve_noise_config(table_name, table, df)
        if not noise_config:
            return df
        return self.noise_injector.apply(df, noise_config)

    def _update_context(self, table_name: str, df: pd.DataFrame) -> None:
        """
        Update the context with key columns from the generated batch.

        Smart Context Logic:
        1. Store Primary Key ('id')
        2. Store columns used as foreign keys by children (parent_key)
        3. Store columns used in Relationship filters (Logic Gap fix)
        4. Store columns used in 'relative_to' date constraints (Time Travel fix)
        """
        cols_to_store = self._collect_context_columns(table_name, df)
        if not cols_to_store:
            return

        # Always accumulate the full PK array so FK sampling is unbiased
        # regardless of how large the parent table grows.  The context itself
        # is still capped (for memory), but _pk_store is PK-only and cheap.
        if "id" in df.columns:
            pk_vals = df["id"].dropna().values
            if table_name in self._pk_store:
                self._pk_store[table_name] = np.concatenate(
                    [self._pk_store[table_name], pk_vals]
                )
            else:
                self._pk_store[table_name] = pk_vals
        for key in {r.parent_key for r in self.config.relationships
                    if r.parent_table == table_name and r.parent_key != "id" and not r.filters}:
            if key in df.columns:
                vals = df[key].dropna().values
                kept = self._key_store.get((table_name, key))
                self._key_store[(table_name, key)] = vals if kept is None else np.concatenate([kept, vals])
        self._record_coverage(table_name, df, append=True)

        ctx_df = df[cols_to_store].copy()
        # Parents of a custom generator keep every row: ctx.parent() must find
        # the parent of each child, not of the first 50,000.
        cap = None if self._feeds_custom_generator(table_name) else self.MAX_CONTEXT_ROWS

        if table_name not in self.context:
            if cap is not None and len(ctx_df) > cap:
                ctx_df = ctx_df.sample(n=self.MAX_CONTEXT_ROWS, random_state=int(self.rng.integers(0, 2**31)))
            self.context[table_name] = ctx_df
        else:
            current_len = len(self.context[table_name])
            if cap is not None and current_len >= cap:
                return

            rows_to_add = ctx_df if cap is None else ctx_df.iloc[:cap - current_len]
            self.context[table_name] = pd.concat(
                [self.context[table_name], rows_to_add],
                ignore_index=True,
            )

    def generate_batches(self, table_name: str) -> Any:
        """
        Yield batches of generated data for a table.

        Args:
            table_name: Name of the table to generate

        Yields:
            DataFrame batch
        """
        table = self.config.get_table(table_name)
        if table is None:
            raise ValueError(f"Table '{table_name}' not found in schema")

        self._reset_exact_rate_state(table_name)
        for key in [k for k in self._first_child_parents if k[2] == table_name]:
            del self._first_child_parents[key]

        # Reference table with inline data - yield as single batch
        if table.is_reference and table.inline_data:
            df = pd.DataFrame(table.inline_data)
            self._update_context(table_name, df)
            yield df
            return

        columns = self.config.get_columns(table_name)
        total_rows = self._planned_row_count(table_name, table.row_count)

        exact_curves = self._get_exact_outcome_curves(table_name)
        if exact_curves:
            with self._anchor("fact", table_name):
                fact_df = self._generate_fact_table(table_name, table, columns, exact_curves)
            if fact_df is not None:
                # Record this table's temporal density so child tables can weight
                # FK and date sampling by it. It is derived from the generated rows,
                # since the plan is local to _generate_fact_table, using the first
                # exact curve's time column.
                _curve_time_col = getattr(exact_curves[0], "time_column", "date")
                self._parent_temporal_density[table_name] = TemporalDensityMap.from_dataframe(
                    table=table_name,
                    time_column=_curve_time_col,
                    df=fact_df,
                )
                # Enforce RateCurve targets (a proportional pass that keeps AME at 0).
                fact_df = self._run_pass("rate_curves", table_name, 0,
                                         self._apply_rate_curves, fact_df, table_name)
                self._update_context(table_name, fact_df)
                output_df = self._run_pass("noise", table_name, 0,
                                           self._apply_configured_noise,
                                           fact_df.copy(), table_name, table)
                yield output_df
                return

        # A 0-row table is a valid (empty) table — emit it with its columns so it
        # still appears in the output and any child FK lookup finds an empty parent
        # rather than a missing key.
        if total_rows == 0:
            empty = pd.DataFrame({c.name: pd.Series(dtype="object") for c in columns})
            self._update_context(table_name, empty)
            yield empty
            return

        rows_generated = 0

        while rows_generated < total_rows:
            batch_size = min(self.batch_size, total_rows - rows_generated)

            # Generate batch
            data = {}
            df_batch = pd.DataFrame()

            self._batch_pins.pop(table_name, None)
            for column in self._dependency_order(self._prose_last(table_name, columns),
                                                 self._eligibility_follows(table_name)):
                with self._anchor("column", table_name, column.name, rows_generated):
                    values = self.generate_column(table_name, column, batch_size, df_batch)
                data[column.name] = values
                df_batch[column.name] = values
                pins = self._batch_pins.get(table_name)
                if pins is not None:
                    pins.apply(data, df_batch)

            # Restore the declared column order (generation order may differ
            # when depends_on forced a parent to be generated first).
            df_batch = pd.DataFrame(data)[[c.name for c in columns]]

            # Apply formulas
            df_batch = self._run_pass("formulas", table_name, rows_generated,
                                      self._apply_formula_columns, df_batch, table_name)

            # Apply conditional / MAR missingness (null_when, missing_if)
            df_batch = self._run_pass("missingness", table_name, rows_generated,
                                      self._apply_informative_missingness, df_batch, table_name)

            # Apply legacy conditional nulls (null_if)
            df_batch = self._run_pass("null_if", table_name, rows_generated,
                                      self._apply_null_if, df_batch, table_name)

            # Apply exact incidence control (exact_incidence mode)
            df_batch = self._run_pass("exact_incidence", table_name, rows_generated,
                                      self._apply_exact_incidence, df_batch, table_name,
                                      rows_generated)

            # Apply within-entity time-series autocorrelation (time_series spec)
            df_batch = self._run_pass("time_series", table_name, rows_generated,
                                      self._apply_time_series_columns, df_batch, table_name)

            # Apply state machine terminal states (__state_machine__)
            df_batch = self._run_pass("state_machine", table_name, rows_generated,
                                      self._apply_state_machine, df_batch, table_name)

            # Apply hierarchical ICC cluster effects from parent tables
            df_batch = self._run_pass("cluster_effects", table_name, rows_generated,
                                      self._apply_cluster_effects, df_batch, table_name)

            # Denormalized parent attributes must agree with the parent row
            # (a transaction's merchant_city is the merchant's city)
            df_batch = self._run_pass("denormalized", table_name, rows_generated,
                                      self._fix_denormalized_parent_columns, df_batch, table_name)

            # A child event cannot predate the parent it belongs to (an order
            # before the customer signed up).
            df_batch = self._run_pass("causality", table_name, rows_generated,
                                      self._fix_cross_table_temporal, df_batch, table_name)

            # And a row in a self-referential hierarchy cannot predate the row
            # it nests inside. Registered on BOTH pipelines: `anchored` is the
            # default, so a pass wired only into the legacy path is dead code.
            df_batch = self._run_pass("self_causality", table_name, rows_generated,
                                      self._fix_self_referential_temporal,
                                      df_batch, table_name)

            # Apply column correlations (Iman-Conover)
            df_batch = self._run_pass("correlations", table_name, rows_generated,
                                      self._apply_correlations, df_batch, table_name)

            # Post-process
            df_batch = self._run_pass("correlated_columns", table_name, rows_generated,
                                      self._fix_correlated_columns, df_batch, table_name)

            # Apply events
            table_events = [e for e in self.config.events if e.table == table_name]
            for event in table_events:
                df_batch = self._run_pass("event:" + str(event.name), table_name,
                                          rows_generated, self.apply_event,
                                          df_batch, event)

            # Apply business rule constraints
            df_batch = self._run_pass("constraints", table_name, rows_generated,
                                      self.apply_constraints, df_batch, table)

            # Re-apply formulas AFTER constraints: a constraint may change a base column
            # (e.g. cap daily hours), and any formula derived from it (billed = hours * rate)
            # must reflect the constrained value, not the pre-constraint one. Formulas are
            # idempotent, so re-running is safe when nothing changed.
            df_batch = self._run_pass("formulas", table_name, rows_generated,
                                      self._apply_formula_columns, df_batch, table_name)

            # Apply per-column anomaly injection
            df_batch = self._run_pass("anomalies", table_name, rows_generated,
                                      self._apply_anomalies, df_batch, table_name)

            # Apply outcome curves (Trends/Seasonality)
            df_batch = self._run_pass("outcome_curves", table_name, rows_generated,
                                      self.apply_outcome_curves, df_batch, table_name)

            # Enforce RateCurve targets with a post-generation proportional pass.
            # Runs after apply_outcome_curves so numeric aggregates are untouched.
            df_batch = self._run_pass("rate_curves", table_name, rows_generated,
                                      self._apply_rate_curves, df_batch, table_name,
                                      rows_generated)

            # Relative-curve cross-batch sum correction. For tables using relative curves (not exact), accumulate running
            # per-period totals and apply a correction factor per batch so the
            # final sum per period converges to the implied target.
            df_batch = self._run_pass("rebalance", table_name, rows_generated,
                                      self._rebalance_relative_batch, df_batch, table_name)

            # Apply null_rate / nullable nulls LAST — after correlations,
            # time-series, and rate curves, so the statistical passes see full
            # values and MNAR/MAR conditions are evaluated on final values.
            df_batch = self._run_pass("null_rates", table_name, rows_generated,
                                      self._apply_null_rates, df_batch, table_name)

            # Update context for future batches/tables
            self._update_context(table_name, df_batch)
            output_df = self._run_pass("noise", table_name, rows_generated,
                                       self._apply_configured_noise,
                                       df_batch.copy(), table_name, table)
            yield output_df

            rows_generated += batch_size

        # Propagate the temporal density map transitively to this table, so its
        # children can weight FK sampling by the inherited density.
        self._propagate_density_map(table_name)

    def apply_constraints(self, df: pd.DataFrame, table: Any) -> pd.DataFrame:
        """
        Apply business rule constraints to generated data.

        Args:
            df: DataFrame batch to constrain
            table: Table definition containing constraints

        Returns:
            Constrained DataFrame
        """
        if not hasattr(table, 'constraints') or not table.constraints:
            return df

        for constraint in table.constraints:
            df = self._apply_single_constraint(df, constraint)

        return df

    def apply_outcome_curves(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """
        Apply temporal outcome curves to force data to match trends/seasonality.
        
        This overrides the base distribution with the high-level constraints
        defined in the prompt (e.g. "seasonal peaks", "upward trend").
        """
        if not hasattr(self.config, 'outcome_curves') or not self.config.outcome_curves:
            return df
        
        # Filter curves for this table - handle both dict and Pydantic object
        curves = []
        for c in self.config.outcome_curves:
            # Get table name from curve (handle both dict and object)
            c_table = c.table if hasattr(c, 'table') else c.get('table')
            if c_table == table_name:
                curves.append(c)

        for curve in curves:
            try:
                # Access attributes (Pydantic) or dict keys
                target_col = curve.column if hasattr(curve, 'column') else curve['column']
                time_col = curve.time_column if hasattr(curve, 'time_column') else curve['time_column']
                points = curve.curve_points if hasattr(curve, 'curve_points') else curve.get('curve_points', [])
                pattern_type = curve.pattern_type if hasattr(curve, 'pattern_type') else curve.get('pattern_type', 'seasonal')
                
                if target_col not in df.columns:
                    continue
                if time_col not in df.columns:
                    continue
                    
                if not points:
                    continue
                
                # Convert Pydantic CurvePoint objects to dicts if needed
                point_dicts = []
                for p in points:
                    p_dict = {}
                    if hasattr(p, 'month'):
                        p_dict = {'month': p.month, 'relative_value': p.relative_value}
                    elif isinstance(p, dict):
                        p_dict = p.copy()
                    
                    # Normalize X axis to 'month'
                    x_val = p_dict.get('month', p_dict.get('day', p_dict.get('x', 1)))
                    if isinstance(x_val, str) and '-' in x_val:
                        try:
                            x_val = pd.to_datetime(x_val).month
                        except (TypeError, ValueError, OverflowError):
                            x_val = 1
                    p_dict['month'] = pd.to_numeric(x_val, errors='coerce')
                    
                    # Normalize Y axis to 'relative_value'
                    y_val = p_dict.get('relative_value', p_dict.get('target_value', p_dict.get('value', 1.0)))
                    p_dict['relative_value'] = pd.to_numeric(y_val, errors='coerce')
                    
                    if not pd.isna(p_dict['month']) and not pd.isna(p_dict['relative_value']):
                        point_dicts.append(p_dict)
                        
                points = point_dicts
                
                # Sort points by order (month or progress)
                points.sort(key=lambda x: x.get('month', 1))

                # Extract time components
                if not pd.api.types.is_datetime64_any_dtype(df[time_col]):
                    timestamps = pd.to_datetime(df[time_col], errors='coerce')
                else:
                    timestamps = df[time_col]

                if target_col == time_col or pd.api.types.is_datetime64_any_dtype(df[target_col]):
                    df[target_col] = self._apply_time_density_curve(
                        timestamps=timestamps,
                        points=points,
                        pattern_type=pattern_type,
                        time_unit=getattr(curve, "time_unit", "month"),
                        params=self._get_column_params(table_name, time_col),
                    )
                    continue

                # Initialize factors
                row_factors = np.ones(len(df))

                # STRATEGY 1: SEASONAL (Cyclic 1-12)
                if pattern_type in ['seasonal', 'cyclic']:
                    months = timestamps.dt.month
                    scaling_factors = np.ones(13)  # Index 1-12

                    x_known = np.array([p['month'] for p in points])
                    y_known = np.array([p['relative_value'] for p in points])

                    # Cyclic interpolation: wrap months outside declared range
                    # around the 12-month cycle instead of clamping to endpoints.
                    x_cyclic = np.concatenate([x_known - 12, x_known, x_known + 12])
                    y_cyclic = np.concatenate([y_known, y_known, y_known])

                    for m in range(1, 13):
                        scaling_factors[m] = np.interp(m, x_cyclic, y_cyclic)

                    row_factors = scaling_factors[months.fillna(1).astype(int).values]

                # STRATEGY 2: GROWTH/TREND (Linear over absolute time)
                elif pattern_type in ['growth', 'trend', 'increase', 'decline']:
                    # Normalize time to 0.0 - 1.0 range
                    t_min = timestamps.min()
                    t_max = timestamps.max()
                    
                    if t_min == t_max:
                        row_factors = np.ones(len(df))
                    else:
                        # Convert to numeric (timestamps)
                        t_numerics = timestamps.astype(np.int64)
                        t_start = t_numerics.min()
                        t_range = t_numerics.max() - t_start
                        
                        # Normalize 0.0 to 1.0
                        t_norm = (t_numerics - t_start) / t_range
                        
                        # Map points (assume points are mapped 1-12 or 0.0-1.0?)
                        # The LLM outputs "month" 1-12 usually. Let's map 1=Start, 12=End?
                        # Or safer: interpolating 1-12 across the whole range.
                        
                        x_known = np.array([p['month'] for p in points])
                        y_known = np.array([p['relative_value'] for p in points])

                        # Normalize x_known to 0.0-1.0 relative to its own range so
                        # multi-year curves (e.g. month indices 1-36) work correctly.
                        x_range = max(x_known.max() - x_known.min(), 1.0)
                        x_known_norm = (x_known - x_known.min()) / x_range

                        row_factors = np.interp(t_norm, x_known_norm, y_known)

                # Apply!
                df[target_col] = df[target_col] * row_factors

                # Hold the period totals and the declared bounds together. Both
                # can be satisfied whenever the arithmetic allows; when it cannot,
                # the schema is contradictory and says so instead of choosing.
                df = self._fit_curve_within_bounds(
                    df, table_name, target_col, time_col,
                    getattr(curve, "time_unit", "month"),
                )
                self._warn_curve_bound_violations(df, table_name, target_col)

            except Exception as e:  # noqa: BLE001 - a curve that cannot be applied warns and leaves the table as generated
                warn(f"Failed to apply outcome curve for {table_name}: {e}", ConformanceWarning)
                continue
                
        return df

    # ------------------------------------------------------------------
    # RateCurve enforcement
    # ------------------------------------------------------------------

    def _batch_plan(self, key: tuple, table_name: str, rate: float) -> Dict[int, int]:
        """Return the table-wide split of ``round_half_up(rate * rows)`` over its batches.

        Batch sizes follow from the planned row count and ``batch_size``, so the
        split is known before the first batch is generated. The result maps each
        batch's starting row offset to the positives that batch owes.
        """
        plan = self._exact_rate_state.get(key)
        if plan is None:
            table = self.config.get_table(table_name)
            total = self._planned_row_count(table_name, table.row_count if table else 0)
            offsets = list(range(0, total, self.batch_size))
            sizes = [min(self.batch_size, total - start) for start in offsets]
            shares = largest_remainder_split(
                [rate * size for size in sizes], round_half_up(rate * total))
            plan = self._exact_rate_state[key] = dict(zip(offsets, shares, strict=True))
        return plan

    def _batch_quota(self, key: tuple, table_name: str, rate: float, n_rows: int,
                     row_offset: Optional[int]) -> int:
        """Positives owed by the ``n_rows`` rows starting at ``row_offset``.

        A batch takes the share planned for its starting offset. A pass over a
        whole table (``row_offset`` is None) is exact on its own:
        ``round_half_up(rate * n_rows)``.
        """
        if row_offset is not None:
            share = self._batch_plan(key, table_name, rate).get(row_offset)
            if share is not None:
                return min(n_rows, share)
        return min(n_rows, round_half_up(rate * n_rows))

    def _cumulative_quota(self, key: tuple, rate: float, n_rows: int) -> int:
        """Positives owed by the next ``n_rows`` rows of a group of unknown size.

        Running totals per ``key`` keep the positives assigned so far equal to
        ``round_half_up(rate * rows_seen)``, so the group total is exact and
        each step stays within one of ``rate * n_rows``.
        """
        state = self._exact_rate_totals
        seen, assigned = state.get(key, (0, 0))
        seen += n_rows
        quota = max(0, min(n_rows, round_half_up(rate * seen) - assigned))
        state[key] = (seen, assigned + quota)
        return int(quota)

    def _reset_exact_rate_state(self, table_name: str) -> None:
        """Forget the running totals of ``table_name`` before a fresh generation."""
        for store in (self._exact_rate_state, self._exact_rate_totals):
            for key in [k for k in store if k[0] == table_name]:
                del store[key]

    def _apply_rate_curves(self, df: pd.DataFrame, table_name: str,
                           row_offset: Optional[int] = None) -> pd.DataFrame:
        """Enforce exact per-period rate targets for boolean/categorical columns.

        For each ``RateCurve`` attached to this table, the method:

        1. Groups rows by period using the declared ``time_column``.
        2. Resolves the target rate for each observed period via optional linear
           interpolation between anchor points (``RateCurve.interpolate=True``).
        3. Flips exactly ``round_half_up(n_period × rate)`` rows to ``true_value`` using
           the integer-rounding and remainder-correction step the FactEngine
           uses for aggregate targets, so each period's rate is exact to the
           nearest row.

        This is a **pure post-generation pass**: it changes *which* rows are
        classified as positive but never mutates any numeric aggregate column,
        so the FactEngine's exact totals are preserved.
        """
        rate_curves = getattr(self.config, "rate_curves", None)
        if not rate_curves:
            return df

        table_curves = [rc for rc in rate_curves if getattr(rc, "table", None) == table_name]
        if not table_curves:
            return df

        for rc in table_curves:
            if rc.column not in df.columns:
                warn(
                    f"RateCurve: column '{rc.column}' not found in '{table_name}'. "
                    "Skipping rate enforcement.",
                    ConformanceWarning,
                )
                continue
            if rc.time_column not in df.columns:
                warn(
                    f"RateCurve: time_column '{rc.time_column}' not found in "
                    f"'{table_name}'. Skipping rate enforcement.",
                    ConformanceWarning,
                )
                continue
            if not rc.rate_points:
                continue
            df = self._enforce_rate_curve(df, rc, row_offset)

        return df

    def _flat_month_counts(self, df: pd.DataFrame, rc: Any, row_month_idx: Any,
                           month_to_rate: Dict[int, float], rate: float,
                           row_offset: Optional[int]) -> Dict[int, int]:
        """Split a flat curve's batch share over the months present in ``df``.

        The batch owes its planned share of the table total; months receive it
        by largest remainder against ``rate * month_rows``.
        """
        months = [m for m in month_to_rate if (row_month_idx == m).any()]
        sizes = [int((row_month_idx == m).sum()) for m in months]
        table_name = str(rc.table)
        share = self._batch_quota((table_name, "rate_curve", rc.column),
                                  table_name, rate, len(df), row_offset)
        counts = largest_remainder_split([rate * n for n in sizes], min(share, sum(sizes)))
        return {m: min(c, n) for m, c, n in zip(months, counts, sizes, strict=True)}

    def _enforce_rate_curve(self, df: pd.DataFrame, rc: Any,
                            row_offset: Optional[int] = None) -> pd.DataFrame:
        """Enforce one ``RateCurve`` with remainder-corrected rounding.

        For each observed monthly period, the target rate is resolved (with
        optional interpolation), then exactly ``round_half_up(n_period × rate)`` rows
        are randomly selected to carry ``rc.true_value``; a month whose rows
        span several batches is counted cumulatively, so the whole month holds
        that many. A flat curve (the
        single anchor ``period: all``) is instead exact over the whole table,
        counting cumulatively across months and batches.

        Args:
            df: The table DataFrame to mutate (a copy is made internally).
            rc: A ``RateCurve`` Pydantic model instance.
            row_offset: Starting row of ``df`` within its table when ``df`` is
                one batch; None when ``df`` is the whole table.
        Returns:
            Modified copy of ``df`` with the rate constraint enforced.
        """
        timestamps = pd.to_datetime(df[rc.time_column], errors="coerce")
        if timestamps.isna().all():
            return df

        # ── Parse anchor points ──────────────────────────────────────────
        # rate_points: [{"period": "2024-01" | "01" | integer_month | "all", "rate": 0.03}]
        # Anchors are stored as (year, month) tuples for YYYY-MM formats, a
        # bare 1-based CALENDAR month (01-12) for the single-year shorthand,
        # or a bare running-period index for anything past 12.  We convert
        # everything to running-month indices AFTER we know the data's
        # start_year/start_month so that multi-year curves ("2025-01" → idx
        # 1, "2026-01" → idx 13) are handled correctly rather than silently
        # colliding on the bare month number.
        ym_anchors: Dict[tuple, float] = {}          # (year, month) → rate  (YYYY-MM form)
        calendar_month_anchors: Dict[int, float] = {}  # calendar month 1-12 → rate (bare shorthand, no year named)
        bare_anchors: Dict[int, float] = {}          # 1-based running index → rate (period > 12)
        all_period_rate: Optional[float] = None

        for point in rc.rate_points:
            period_str = str(point.get("period", "")).strip()
            rate = float(point.get("rate", 0.0))

            if period_str.lower() == "all":
                all_period_rate = rate
                continue
            # YYYY-MM — store with year so multi-year curves don't collide
            if len(period_str) == 7 and period_str[4] == "-":
                try:
                    y, m = int(period_str[:4]), int(period_str[5:])
                    ym_anchors[(y, m)] = rate
                    continue
                except ValueError:
                    pass
            # "01" … "12" — no year named. Ambiguous between "the Nth
            # period of the series" and "this calendar month" when the
            # series is exactly one year long, which is by far the most
            # common case (RateCurveBuilder's default is 12 periods, one
            # per calendar month); treated as calendar month below, applied
            # to EVERY year actually present in the data, since a
            # no-year-named anchor is a recurring seasonal pattern, not a
            # pin to a specific absent year. A story-extracted "Q1"/
            # "January" with no explicit year lands here for exactly this
            # reason — see _extract_rate_curves in story_parser.py.
            if period_str.isdigit() and 1 <= int(period_str) <= 12:
                calendar_month_anchors[int(period_str)] = rate
                continue
            # bare integer > 12 → period index (1-based running month)
            try:
                bare_anchors[int(period_str)] = rate
            except ValueError:
                warn(f"RateCurve: unrecognised period format '{period_str}'. Skipping anchor.", ConformanceWarning)

        if not ym_anchors and not calendar_month_anchors and not bare_anchors and all_period_rate is None:
            return df

        # ── Compute 1-based running month index for every row ────────────
        valid_ts = timestamps.dropna()
        if valid_ts.empty:
            return df
        start_year = int(valid_ts.dt.year.min())
        start_month = int(valid_ts.dt.month.min())

        row_month_idx = (
            (timestamps.dt.year - start_year) * 12
            + (timestamps.dt.month - start_month)
            + 1
        ).fillna(-1).astype(int)

        observed_indices = sorted(idx for idx in row_month_idx.unique() if idx > 0)
        if not observed_indices:
            return df
        max_idx = max(observed_indices)

        if calendar_month_anchors and not ym_anchors and not bare_anchors:
            # Pure calendar-month case (no year named anywhere): interpolate
            # ONCE across months 1-12 and reuse that single 12-month curve
            # for every year present. Converting these to running indices
            # and interpolating across the WHOLE multi-year axis instead
            # would blend December's high rate into next January's low one
            # linearly across the anchor gap between them (e.g. December at
            # idx 12 and the next February at idx 14 would leave January at
            # idx 13 roughly halfway between the two rates). Year boundaries
            # are therefore never treated as points on one continuous line.
            cal_months = np.array(sorted(calendar_month_anchors.keys()), dtype=float)
            cal_rates = np.array([calendar_month_anchors[int(m)] for m in cal_months], dtype=float)
            all_cal_months = np.arange(1, 13, dtype=float)
            if rc.interpolate and len(cal_months) >= 2:
                cal_curve = np.clip(np.interp(all_cal_months, cal_months, cal_rates), 0.0, 1.0)
                calendar_rate_by_month = {int(m): float(r) for m, r in zip(all_cal_months, cal_curve, strict=True)}
            else:
                calendar_rate_by_month = {int(m): float(r) for m, r in calendar_month_anchors.items()}

            month_to_rate: Dict[int, float] = {}
            for idx in observed_indices:
                calendar_month = ((start_month - 1 + idx - 1) % 12) + 1
                if calendar_month in calendar_rate_by_month:
                    month_to_rate[idx] = calendar_rate_by_month[calendar_month]
            if all_period_rate is not None:
                for obs_idx in observed_indices:
                    month_to_rate.setdefault(obs_idx, all_period_rate)
        else:
            # Mixed or explicit-year case: convert everything to running
            # indices and interpolate across the whole axis, since an
            # explicit year is a pin to one specific point in time, not a
            # recurring pattern to replicate.
            anchors: Dict[int, float] = dict(bare_anchors)
            for month, rate in calendar_month_anchors.items():
                anchors[month - start_month + 1] = rate
            for (y, m), rate in ym_anchors.items():
                running_idx = (y - start_year) * 12 + (m - start_month) + 1
                anchors[running_idx] = rate

            interp_months = np.arange(1, max_idx + 1, dtype=float)

            # "all" sentinel: flat rate across every period — fill anchors
            # for all observed indices if no explicit anchors were
            # provided, or if there are observed months not covered.
            if all_period_rate is not None:
                for obs_idx in observed_indices:
                    anchors.setdefault(obs_idx, all_period_rate)

            anchor_months = np.array(sorted(anchors.keys()), dtype=float)
            anchor_rates = np.array([anchors[int(m)] for m in anchor_months], dtype=float)

            if rc.interpolate and len(anchor_months) >= 2:
                interp_rates = np.clip(
                    np.interp(interp_months, anchor_months, anchor_rates), 0.0, 1.0
                )
            else:
                # Nearest-anchor (no interpolation): only declared periods are constrained
                interp_rates = np.full(len(interp_months), np.nan)
                for i, m in enumerate(interp_months):
                    if int(m) in anchors:
                        interp_rates[i] = anchors[int(m)]

            month_to_rate = {
                int(m): float(r)
                for m, r in zip(interp_months, interp_rates, strict=True)
                if not np.isnan(r)
            }

        # ── exact enforcement per period ──────────────────────────────────
        df = df.copy()
        true_val = rc.true_value

        # For a string categorical (true_value is one of several labels), the
        # negative class must be reassigned to a DIFFERENT label — otherwise the
        # base incidence of true_value leaks on top of the declared rate. Capture
        # the other labels from the originally-generated values, once.
        other_labels = None
        if not isinstance(true_val, bool) and isinstance(true_val, str):
            other_labels = [
                v for v in pd.unique(df[rc.column])
                if v != true_val and pd.notna(v)
            ]

        # A curve whose only anchor is "all" is one flat rate for the whole
        # table: its positives are counted cumulatively across months and
        # batches so the total is exactly round_half_up(N * rate). Per-period anchors
        # are each exact within their own period.
        is_flat = (all_period_rate is not None and not ym_anchors
                   and not calendar_month_anchors and not bare_anchors)
        flat_counts: Dict[int, int] = {}
        if is_flat and all_period_rate is not None:
            flat_counts = self._flat_month_counts(
                df, rc, row_month_idx, month_to_rate, all_period_rate, row_offset)

        for month_idx, target_rate in month_to_rate.items():
            period_mask = row_month_idx == month_idx
            if not period_mask.any():
                continue

            period_indices = df.index[period_mask].to_numpy()
            n_period = len(period_indices)

            if is_flat:
                target_count = flat_counts.get(month_idx, 0)
            else:
                calendar_period = start_year * 12 + start_month - 1 + month_idx - 1
                target_count = self._period_quota(rc, calendar_period, target_rate, n_period, row_offset)

            # Randomly choose which rows become the positive class
            chosen_pos = self.rng.choice(period_indices, size=target_count, replace=False)
            chosen_neg = period_indices[~np.isin(period_indices, chosen_pos)]

            df.loc[chosen_pos, rc.column] = true_val
            self._assign_rate_negatives(df, rc.column, true_val, chosen_neg, other_labels)

        return df

    def _period_quota(self, rc: Any, calendar_period: int, rate: float, n_rows: int,
                      row_offset: int | None) -> int:
        """Positives owed by the ``n_rows`` rows of one calendar month of a rate curve.

        A month's rows can arrive over several batches, so batches count
        cumulatively per month (``calendar_period`` is ``year * 12 + month - 1``)
        and the month as a whole holds exactly ``round_half_up(rate * rows)``.
        A pass over a whole table (``row_offset`` is None) is exact on its own.
        """
        if row_offset is None:
            return max(0, min(n_rows, round_half_up(n_rows * rate)))
        return self._cumulative_quota((str(rc.table), "rate_curve_period", rc.column, calendar_period),
                                      rate, n_rows)

    def _assign_rate_negatives(self, df: pd.DataFrame, column: str, true_val: Any,
                               chosen_neg: np.ndarray, other_labels: list[Any] | None) -> None:
        """Give the rows a rate curve did not choose a value other than ``true_val``, in place.

        A boolean flag takes its opposite and a numeric flag 0. On a string
        categorical only rows already holding ``true_val`` are reassigned, to
        another of the column's labels, so the realised rate equals the
        declared one; a column with no other label is left as it is.
        """
        if isinstance(true_val, bool):
            df.loc[chosen_neg, column] = not true_val
        elif isinstance(true_val, (int, float)):
            df.loc[chosen_neg, column] = 0
        elif other_labels:
            neg_vals = df.loc[chosen_neg, column].to_numpy()
            leak = chosen_neg[neg_vals == true_val]
            if len(leak) > 0:
                df.loc[leak, column] = self.rng.choice(other_labels, size=len(leak))

    # ------------------------------------------------------------------
    # Relative-curve cross-batch accumulation
    # ------------------------------------------------------------------

    def _rebalance_relative_batch(
        self,
        df: pd.DataFrame,
        table_name: str,
    ) -> pd.DataFrame:
        """Correct per-period sums so relative curves converge across batches.

        Context
        -------
        ``apply_outcome_curves`` applies relative multipliers independently per
        batch.  This is correct for shaping but doesn't guarantee any specific
        sum across the full table.  When the user supplies a relative curve with
        an avg_transaction_value and a row_count, we can derive an implied total
        target and correct toward it batch by batch.

        Algorithm (remainder correction for floating-point)
        ---------------------------------------------------
        For each period *p* with implied target *T_p*:
        1. Compute *B_p* = sum of the metric column for rows in this batch that
           fall in period *p*.
        2. Look up *R_p* = running total so far (before this batch).
        3. If *B_p* > 0 and *T_p* > *R_p*, apply a multiplicative correction:
               factor = (T_p - R_p) / B_p
           This scales the batch values so that after the batch the running total
           reaches exactly *T_p* (to floating-point precision).
        4. Update *R_p* += factor × *B_p*.

        Conservative guards
        -------------------
        * Only applies to relative-curve columns (NOT exact/absolute curves which
          go through FactEngine and need no correction).
        * Skips the batch if the implied target cannot be resolved.
        * Clamps the correction factor to [0.1, 10.0] to prevent extreme scaling.
        * The running total is per-simulator-instance so the correction is
          consistent across the streaming batch loop.
        """
        relative_curves = [
            c for c in getattr(self.config, "outcome_curves", [])
            if getattr(c, "table", None) == table_name
            and not self.fact_engine.curve_has_exact_targets(c)
        ]
        if not relative_curves:
            return df

        table = self.config.get_table(table_name)
        total_rows = self._planned_row_count(table_name, getattr(table, "row_count", len(df)))
        if total_rows <= 0:
            return df

        # Initialise the running-total dict for this table
        if table_name not in self._relative_curve_totals:
            self._relative_curve_totals[table_name] = {}

        df = df.copy()
        rt = self._relative_curve_totals[table_name]

        for curve in relative_curves:
            col = getattr(curve, "column", None)
            time_col = getattr(curve, "time_column", None)
            points = getattr(curve, "curve_points", []) or []
            avg_tx = getattr(curve, "avg_transaction_value", None)

            if not col or not time_col:
                continue
            if col not in df.columns or time_col not in df.columns:
                continue
            if not points or avg_tx is None or avg_tx <= 0:
                continue

            timestamps = pd.to_datetime(df[time_col], errors="coerce")

            # Build a per-month relative factor for all 12 months by linear
            # interpolation between control points, so interpolated months are
            # corrected too and the shape holds across streamed batches. Control
            # points outside [1, 12] are ignored.
            ctrl: Dict[int, float] = {}
            for point in points:
                if hasattr(point, "month"):
                    m = int(point.month)
                    rv = float(getattr(point, "relative_value", 1.0))
                elif isinstance(point, dict):
                    m = int(point.get("month", 0))
                    rv = float(point.get("relative_value", point.get("target_value", 1.0)))
                else:
                    continue
                if 1 <= m <= 12:
                    ctrl[m] = rv
            if not ctrl:
                continue
            ctrl_months = sorted(ctrl)
            month_factor: Dict[int, float] = {}
            for m in range(1, 13):
                if m in ctrl:
                    month_factor[m] = ctrl[m]
                elif m <= ctrl_months[0]:
                    month_factor[m] = ctrl[ctrl_months[0]]
                elif m >= ctrl_months[-1]:
                    month_factor[m] = ctrl[ctrl_months[-1]]
                else:
                    lo = max(c for c in ctrl_months if c <= m)
                    hi = min(c for c in ctrl_months if c >= m)
                    frac = (m - lo) / (hi - lo)
                    month_factor[m] = ctrl[lo] + frac * (ctrl[hi] - ctrl[lo])

            # Implied per-row mean for a month = avg_tx * (month_factor / mean_factor), so the
            # overall table mean stays ~avg_tx and only the SHAPE follows the curve. The
            # per-month target is that mean times the month's ACTUAL accumulated row count
            # (tracked across batches), not a uniform total_rows/12 assumption.
            mean_factor = sum(month_factor.values()) / 12.0
            if mean_factor <= 0:
                continue

            count_key_prefix = f"{col}:cnt_month_"
            sum_key_prefix = f"{col}:sum_month_"

            for month_idx in range(1, 13):
                batch_month_mask = timestamps.dt.month == month_idx
                n_batch = int(batch_month_mask.sum())
                if n_batch == 0:
                    continue
                batch_sum = float(df.loc[batch_month_mask, col].sum())
                if batch_sum <= 0:
                    continue

                ckey = count_key_prefix + str(month_idx)
                skey = sum_key_prefix + str(month_idx)
                prev_count = rt.get(ckey, 0.0)
                prev_sum = rt.get(skey, 0.0)

                new_count = prev_count + n_batch
                per_row_target = avg_tx * (month_factor[month_idx] / mean_factor)
                cumulative_target = per_row_target * new_count

                remaining = cumulative_target - prev_sum
                correction = np.clip(remaining / batch_sum, 0.1, 10.0) if remaining > 0 else 1.0
                if abs(correction - 1.0) > 1e-9:
                    df.loc[batch_month_mask, col] = df.loc[batch_month_mask, col] * correction

                rt[ckey] = new_count
                rt[skey] = prev_sum + float(df.loc[batch_month_mask, col].sum())

        return df

    # ------------------------------------------------------------------
    # Deep hierarchy temporal density propagation
    # ------------------------------------------------------------------

    def _propagate_density_map(self, table_name: str) -> None:
        """Transitively push temporal density from ancestors to ``table_name``.

        After every table is fully generated, this method checks whether any
        parent of ``table_name`` has a ``TemporalDensityMap``.  If so, and
        ``table_name`` doesn't already have its own map, we create a proxy
        map via ``TemporalDensityMap.from_parent_weights()`` so that
        *grandchild* tables can later do Level-1 FK weighting relative to
        ``table_name``'s density — which transitively reflects the grandparent's
        temporal curve.

        This enables full multi-level hierarchy temporal coherence without any
        user configuration::

            regions (curve) → stores (proxy) → sales (proxy)

        In this chain, ``sales.store_id`` will be weighted by ``stores``' proxy
        density, which reflects ``regions``' exact curve.
        """
        if table_name in self._parent_temporal_density:
            return  # Already has its own map (exact or previously propagated)

        # Find all parent tables of table_name via FK relationships
        for rel in self.config.relationships:
            if rel.child_table != table_name:
                continue
            parent_map = self._parent_temporal_density.get(rel.parent_table)
            if parent_map is None or not parent_map.buckets:
                continue

            # Resolve the best time column for this child table
            child_time_col = "date"
            child_cols = {c.name for c in self.config.get_columns(table_name)}
            for candidate in TemporalDensityMap._TIME_CANDIDATES:
                if candidate in child_cols:
                    child_time_col = candidate
                    break
            else:
                for col in self.config.get_columns(table_name):
                    if col.type == "date":
                        child_time_col = col.name
                        break

            self._parent_temporal_density[table_name] = TemporalDensityMap.from_parent_weights(
                child_table=table_name,
                child_time_column=child_time_col,
                parent_map=parent_map,
            )
            return  # Use the first parent that has a map

    def _fit_curve_within_bounds(self, df: pd.DataFrame, table_name: str,
                                 column_name: str, time_col: str,
                                 time_unit: str = "month") -> pd.DataFrame:
        """Hold the curve's period totals AND the column's declared min/max.

        Scaling values to hit each period's target can push rows outside the
        declared bounds, which would accept a declaration and then break it.

        Both can hold whenever the arithmetic allows it. For each period the
        target sum S is already encoded in the values the curve produced, so
        it is preserved exactly while the rows are pulled inside [lo, hi]:
        clip, then redistribute the residual across the rows that still have
        headroom, repeating until it closes. Sum is conserved at every step,
        so the period total never moves.

        It is impossible only when S falls outside [n·lo, n·hi]. There is no
        set of n values inside the bounds that adds to S, so the schema is
        genuinely contradictory and says so with the arithmetic that proves
        it, rather than quietly picking one declaration over the other.
        """
        params = self._get_column_params(table_name, column_name)
        lo, hi = params.get("min"), params.get("max")
        lo = float(lo) if isinstance(lo, (int, float)) and not isinstance(lo, bool) else None
        hi = float(hi) if isinstance(hi, (int, float)) and not isinstance(hi, bool) else None
        if lo is None and hi is None:
            return df
        if lo is not None and hi is not None and lo > hi:
            return df

        values = pd.to_numeric(df[column_name], errors="coerce")
        if values.dropna().empty:
            return df

        if time_col in df.columns:
            stamps = pd.to_datetime(df[time_col], errors="coerce")
            freq = {"day": "D", "week": "W", "month": "MS"}.get(str(time_unit), "MS")
            periods = stamps.dt.to_period({"D": "D", "W": "W", "MS": "M"}[freq])
        else:
            periods = pd.Series(0, index=df.index)

        from misata.feasibility import Conflict, InfeasibleSchema

        out = values.copy()
        conflicts: List[Conflict] = []
        for period, idx in df.groupby(periods.values, dropna=False).groups.items():
            block = values.loc[idx].dropna()
            n = len(block)
            if n == 0:
                continue
            target = float(block.sum())
            floor_total = n * lo if lo is not None else float("-inf")
            ceil_total = n * hi if hi is not None else float("inf")

            if target < floor_total - 1e-6 or target > ceil_total + 1e-6:
                bound = (f"min={lo:g}" if target < floor_total else f"max={hi:g}")
                needed = floor_total if target < floor_total else ceil_total
                where = f"{table_name}.{column_name}"
                conflicts.append(Conflict(
                    kind="curve_exceeds_column_bounds",
                    where=where,
                    declarations=[f"outcome_curve on {where}", f"{bound} on {column_name}"],
                    arithmetic=(f"period {period} needs a total of {target:,.2f} across "
                                f"{n} row(s), but {bound} allows {needed:,.2f}"),
                    remedy="widen the bound, change the target, or move rows into this period",
                ))
                continue

            fitted = block.clip(lower=lo, upper=hi).astype(float)
            for _ in range(64):
                residual = target - float(fitted.sum())
                if abs(residual) <= max(1e-9, abs(target) * 1e-12):
                    break
                if residual > 0:
                    headroom = (hi - fitted) if hi is not None else pd.Series(1.0, index=fitted.index)
                else:
                    headroom = (fitted - lo) if lo is not None else pd.Series(1.0, index=fitted.index)
                headroom = headroom.clip(lower=0.0)
                capacity = float(headroom.sum())
                if capacity <= 1e-12:
                    break
                fitted = (fitted + residual * headroom / capacity).clip(lower=lo, upper=hi)
            # Close any float dust on the row with the most room to absorb it.
            residual = target - float(fitted.sum())
            if abs(residual) > 1e-9:
                room = ((hi - fitted) if residual > 0 and hi is not None
                        else (fitted - lo) if residual < 0 and lo is not None
                        else pd.Series(1.0, index=fitted.index))
                if float(room.max()) > abs(residual):
                    fitted.loc[room.idxmax()] += residual
            out.loc[fitted.index] = fitted

        if conflicts:
            raise InfeasibleSchema(conflicts)

        df[column_name] = out
        return df

    def _warn_curve_bound_violations(self, df: pd.DataFrame, table_name: str, column_name: str) -> None:
        """Warn when an outcome curve pushed values past the declared min/max.

        Curve targets take precedence over marginal column bounds; this makes
        the sacrifice visible instead of silent.
        """
        params = self._get_column_params(table_name, column_name)
        lo = params.get("min")
        hi = params.get("max")
        lo = float(lo) if isinstance(lo, (int, float)) and not isinstance(lo, bool) else None
        hi = float(hi) if isinstance(hi, (int, float)) and not isinstance(hi, bool) else None
        if lo is None and hi is None:
            return

        values = pd.to_numeric(df[column_name], errors="coerce").dropna()
        if values.empty:
            return
        below = int((values < lo).sum()) if lo is not None else 0
        above = int((values > hi).sum()) if hi is not None else 0
        if not below and not above:
            return

        parts = []
        if below:
            parts.append(f"{below} row(s) below declared min={lo:g}")
        if above:
            parts.append(f"{above} row(s) above declared max={hi:g}")
        warn(
            f"Outcome curve on '{table_name}.{column_name}' pushed values past the "
            f"column's declared bounds: {'; '.join(parts)}. The curve takes "
            f"precedence over the declared min/max. Widen the bounds or soften "
            f"the curve to avoid this.",
            ConformanceWarning,
        )

    def _get_column_params(self, table_name: str, column_name: str) -> Dict[str, Any]:
        """Return distribution params for a column if present."""
        for column in self.config.get_columns(table_name):
            if column.name == column_name:
                return dict(column.distribution_params)
        return {}

    def _apply_time_density_curve(
        self,
        *,
        timestamps: pd.Series,
        points: List[Dict[str, Any]],
        pattern_type: str,
        time_unit: str,
        params: Dict[str, Any],
    ) -> pd.Series:
        """Resample timestamps by weighted time density instead of multiplying datetimes."""
        clean_timestamps = pd.to_datetime(timestamps, errors="coerce")
        if clean_timestamps.isna().all() or not points:
            return clean_timestamps

        start = pd.to_datetime(params.get("start"), errors="coerce")
        end = pd.to_datetime(params.get("end"), errors="coerce")
        if pd.isna(start):
            start = clean_timestamps.min()
        if pd.isna(end):
            end = clean_timestamps.max()
        if pd.isna(start) or pd.isna(end) or start >= end:
            return clean_timestamps

        if time_unit != "month":
            return clean_timestamps

        windows = list(pd.date_range(start.normalize().replace(day=1), end.normalize().replace(day=1), freq="MS"))
        if not windows:
            return clean_timestamps

        weights = self._resolve_time_density_weights(windows, points, pattern_type)
        if weights.sum() <= 0:
            return clean_timestamps
        probabilities = weights / weights.sum()

        counts = self.rng.multinomial(len(clean_timestamps), probabilities)
        sampled: List[pd.Timestamp] = []
        for window_start, count in zip(windows, counts, strict=True):
            if count <= 0:
                continue
            next_window = window_start + pd.offsets.MonthBegin(1)
            bucket_start = max(window_start, start)
            bucket_end = min(next_window, end + pd.Timedelta(days=1))
            if bucket_start >= bucket_end:
                continue
            start_ns = bucket_start.value
            end_ns = bucket_end.value
            random_ints = self.rng.integers(start_ns, end_ns, size=count)
            sampled.extend(pd.to_datetime(random_ints).tolist())

        if not sampled:
            return clean_timestamps

        sampled_series = pd.Series(pd.to_datetime(sampled))
        if len(sampled_series) < len(clean_timestamps):
            extra = clean_timestamps.sample(
                n=len(clean_timestamps) - len(sampled_series),
                replace=True,
                random_state=int(self.rng.integers(0, 2**31)),
            ).reset_index(drop=True)
            sampled_series = pd.concat([sampled_series, extra], ignore_index=True)
        elif len(sampled_series) > len(clean_timestamps):
            sampled_series = sampled_series.iloc[:len(clean_timestamps)].reset_index(drop=True)

        return sampled_series.sample(frac=1.0, random_state=int(self.rng.integers(0, 2**31))).reset_index(drop=True)

    def _resolve_time_density_weights(
        self,
        windows: List[pd.Timestamp],
        points: List[Dict[str, Any]],
        pattern_type: str,
    ) -> np.ndarray:
        """Convert relative curve points into per-window density weights."""
        if not windows:
            return np.array([], dtype=float)

        x_known = np.array([point["month"] for point in points], dtype=float)
        y_known = np.array([point["relative_value"] for point in points], dtype=float)
        y_known = np.maximum(y_known, 0.0)
        weights = np.ones(len(windows), dtype=float)

        if pattern_type in ["seasonal", "cyclic"]:
            for index, window in enumerate(windows):
                month_value = float(window.month)
                if month_value <= x_known.min():
                    weights[index] = y_known[0]
                elif month_value >= x_known.max():
                    weights[index] = y_known[-1]
                else:
                    weights[index] = np.interp(month_value, x_known, y_known)
        else:
            if len(windows) == 1:
                weights[0] = y_known[-1] if len(y_known) else 1.0
            else:
                x_norm = np.linspace(0.0, 1.0, len(windows))
                x_known_norm = (x_known - x_known.min()) / max(x_known.max() - x_known.min(), 1.0)
                weights = np.interp(x_norm, x_known_norm, y_known)

        return np.maximum(weights, 0.0)

    def _apply_single_constraint(self, df: pd.DataFrame, constraint: Any) -> pd.DataFrame:
        """Apply a single constraint to the DataFrame."""

        # Validate required columns exist
        for col in constraint.group_by:
            if col not in df.columns:
                warn(f"Constraint '{constraint.name}': Column '{col}' not found. Skipping.", ConformanceWarning)
                return df

        if constraint.column and constraint.column not in df.columns:
            warn(f"Constraint '{constraint.name}': Target column '{constraint.column}' not found. Skipping.", ConformanceWarning)
            return df

        if constraint.type == "max_per_group":
            # Cap values per group (e.g., max 8 hours per employee per day)
            if constraint.action == "cap":
                # Simple cap: clip the value column
                df[constraint.column] = df.groupby(constraint.group_by)[constraint.column].transform(
                    lambda x: x.clip(upper=constraint.value)
                )
            elif constraint.action == "redistribute":
                # More complex: redistribute excess across the group
                # For now, just cap
                df[constraint.column] = df.groupby(constraint.group_by)[constraint.column].transform(
                    lambda x: x.clip(upper=constraint.value)
                )

        elif constraint.type == "sum_limit":
            # Limit sum per group (e.g., max 8 total hours per employee per day across projects)
            group_totals = df.groupby(constraint.group_by)[constraint.column].transform("sum")
            over_limit = group_totals > constraint.value
            scale = constraint.value / group_totals
            df.loc[over_limit, constraint.column] = df.loc[over_limit, constraint.column] * scale.loc[over_limit]

        elif constraint.type == "unique_combination":
            # Ensure unique combinations (e.g., one timesheet per employee-project-date)
            if constraint.action == "drop":
                df = self._unique_combination(df, list(constraint.group_by))

        elif constraint.type == "min_per_group":
            # Floor values per group
            if constraint.action == "cap":
                df[constraint.column] = df.groupby(constraint.group_by)[constraint.column].transform(
                    lambda x: x.clip(lower=constraint.value)
                )

        elif constraint.type == "inequality":
            # Row-level ordering rule: column_a OP column_b (e.g. end_date >= start_date).
            df = self._apply_inequality_constraint(df, constraint)

        elif constraint.type == "col_range":
            # Row-level bound: low_column <= column <= high_column (e.g. bid <= sale <= list).
            df = self._apply_col_range_constraint(df, constraint)

        elif constraint.type == "when_then":
            # Conditional implication: a status gates its dependent columns.
            df = self._apply_when_then(df, constraint)

        # lte_parent / sum_lte_parent are cross-table: they need the parent
        # materialised and run in the post-generation pass (generate_all),
        # not here where only one table's batch is visible. balanced_ledger
        # balances whole entries, whose lines can fall in different batches,
        # so it runs in _whole_table_rules.

        return df

    def _whole_table_rules(self, table_name: str, df: pd.DataFrame) -> pd.DataFrame:
        """Re-assert composite keys and column-to-column rules over the
        concatenated table, and balance ledgers: batches are each valid, the
        union may not be, and a journal entry's lines can span batches."""
        table = self.config.get_table(table_name)
        for c in (table.constraints or []):
            if c.type == "unique_combination":
                df = self._renumber_whole_table(df, list(c.group_by), table_name)
            elif c.type == "inequality":
                df = self._apply_inequality_constraint(df, c)
            elif c.type == "balanced_ledger":
                df = self._apply_balanced_ledger(df, c)
        return df.reset_index(drop=True)

    def _renumber_whole_table(self, df: pd.DataFrame, cols: list[str],
                              table_name: str) -> pd.DataFrame:
        """:meth:`_unique_combination` over the whole table, formulas following the numbers.

        A group whose rows fell in different batches is numbered again here,
        after each batch's formulas ran, so a formula reading the number (a
        journal line's side from its line number) is evaluated again on the
        rows whose combination changed. A formula value a later pass blanked
        stays blank.
        """
        position = "__misata_row__"
        numbered = self._unique_combination(df.assign(**{position: np.arange(len(df))}),
                                            cols, table_name)
        rows = numbered.pop(position).to_numpy()
        kept = [c for c in cols if c in df.columns]
        changed = ~(numbered[kept].reset_index(drop=True)
                    .eq(df[kept].iloc[rows].reset_index(drop=True))).all(axis=1).to_numpy()
        formulas = [c.name for c in self.config.get_columns(table_name)
                    if c.distribution_params.get("formula") and c.name in numbered.columns]
        if not changed.any() or not formulas:
            return numbered
        derived = self._apply_formula_columns(numbered.copy(), table_name)
        for name in formulas:
            redo = changed & numbered[name].notna().to_numpy()
            numbered.loc[redo, name] = derived.loc[redo, name]
        return numbered

    def _unique_combination(self, df: pd.DataFrame, cols: List[str],
                            table_name: Optional[str] = None) -> pd.DataFrame:
        """Make ``cols`` unique together. When one of them is a plain integer
        sequence (``line_no``, ``seq``, ``version``), number it within its
        group instead, the way real line numbers work, so no row is lost;
        otherwise drop the repeats."""
        cols = [c for c in cols if c in df.columns]
        if not cols or not df.duplicated(cols).any():
            return df
        seq = [c for c in cols if pd.api.types.is_integer_dtype(df[c])
               and not (c == "id" or c.endswith("_id") or c.endswith("id"))]
        if len(seq) == 1 and len(cols) > 1:
            c = seq[0]
            others = [x for x in cols if x != c]
            params = {}
            if table_name:
                params = next((col.distribution_params or {} for col in self.config.get_columns(table_name)
                               if col.name == c), {})
            lo = params.get("min", 1)
            start = int(lo) if lo is not None and lo >= 0 else 1
            df[c] = (df.groupby(others, sort=False).cumcount() + max(start, 1)).astype(df[c].dtype)
            hi = params.get("max")
            if hi is not None:
                # a group longer than the sequence allows loses its tail rows
                df = df[df[c] <= hi]
            return df.drop_duplicates(subset=cols, keep="first").reset_index(drop=True)
        return df.drop_duplicates(subset=cols, keep="first").reset_index(drop=True)

    def _apply_when_then(self, df: pd.DataFrame, constraint: Any) -> pd.DataFrame:
        """Enforce ``when <condition> then <rule on another column>``.

        The audit side (_detect_status_gating) has always been able to SEE an
        active subscription carrying a cancellation date; this is the
        generation side actually preventing it. Semantics:

        - then="null":      force then_column to NULL where the condition holds.
        - then="not_null":  fill missing values there — with then_value when
          given, else by sampling the column's own non-null values, so fills
          follow the column's real distribution instead of a constant.
        - then="set":       write then_value outright where the condition holds.
        """
        wc, tc = constraint.when_column, constraint.then_column
        if not wc or not tc or constraint.then is None:
            warn(f"Constraint '{constraint.name}': when_then needs "
                          "when_column, then_column and then. Skipping.",
            ConformanceWarning,)
            return df
        if wc not in df.columns or tc not in df.columns:
            warn(f"Constraint '{constraint.name}': column '{wc}' or "
                          f"'{tc}' not found. Skipping.",
            ConformanceWarning,)
            return df

        col = df[wc]
        wv = constraint.when_value
        op = constraint.when_op
        if op == "==":
            mask = col == wv
        elif op == "!=":
            mask = col != wv
        elif op == "in":
            mask = col.isin(wv if isinstance(wv, (list, tuple, set)) else [wv])
        elif op == "not_in":
            mask = ~col.isin(wv if isinstance(wv, (list, tuple, set)) else [wv])
        elif op in (">", ">=", "<", "<="):
            import operator as _op
            ops = {">": _op.gt, ">=": _op.ge, "<": _op.lt, "<=": _op.le}
            mask = ops[op](col, wv)
        else:  # unreachable given the Literal, kept for dict-schema laxity
            return df
        mask = mask.fillna(False)
        if not mask.any():
            return df

        if constraint.then == "null":
            # Object/dtype-safe null: datetimes get NaT, everything else NaN.
            if pd.api.types.is_datetime64_any_dtype(df[tc]):
                df.loc[mask, tc] = pd.NaT
            else:
                if pd.api.types.is_integer_dtype(df[tc]):
                    df[tc] = df[tc].astype("float64")
                df.loc[mask, tc] = np.nan
        elif constraint.then == "not_null":
            need = mask & df[tc].isna()
            if need.any():
                if constraint.then_value is not None:
                    df.loc[need, tc] = constraint.then_value
                else:
                    pool = df.loc[~df[tc].isna(), tc]
                    if len(pool):
                        df.loc[need, tc] = self.rng.choice(
                            pool.to_numpy(), size=int(need.sum()))
                    else:
                        warn(
                            f"Constraint '{constraint.name}': then=not_null has no "
                            f"non-null values in '{tc}' to sample and no then_value; "
                            "those rows stay null.",
                            ConformanceWarning,)
        elif constraint.then == "set":
            df.loc[mask, tc] = constraint.then_value
        return df

    def _apply_balanced_ledger(self, df: pd.DataFrame, constraint: Any) -> pd.DataFrame:
        """Force every journal entry to balance: sum(debit) == sum(credit).

        Real ledgers obey this to the cent; independently drawn debit/credit
        columns never do. Approach, per group:

        1. Make each line one-sided. Whichever of (debit, credit) is larger is
           kept; the other is zeroed. A ledger line is a debit or a credit,
           not both.
        2. Pick a shared entry total T (the max of the two side-sums, so no
           line has to grow past the data's own scale by much) and rescale the
           debit lines to sum to T and the credit lines to sum to T.
        3. Rounding to ``decimals`` leaves a residual on each side; absorb it
           into that side's largest line so both sides equal T exactly.

        An entry whose lines are all on one side has half of them moved to
        the other. An entry with a single line cannot balance, so that line
        is moved into an entry with two or more; declaring ``min_children: 2``
        on the entry relationship means no entry is left with fewer than two.
        Runs over the whole table, so an entry's lines are never split.
        """
        debit_col = getattr(constraint, "debit_column", None)
        credit_col = getattr(constraint, "credit_column", None)
        group_by = constraint.group_by
        decimals = int(getattr(constraint, "decimals", 2) or 2)

        for col in (debit_col, credit_col):
            if not col or col not in df.columns:
                warn(
                    f"Constraint '{constraint.name}': balanced_ledger needs "
                    f"debit_column and credit_column present. Skipping.",
                    ConformanceWarning,
                )
                return df
        if not group_by:
            warn(
                f"Constraint '{constraint.name}': balanced_ledger needs group_by "
                f"(the journal-entry key). Skipping.",
                ConformanceWarning,
            )
            return df

        d = df[debit_col].fillna(0.0).to_numpy(dtype=float).copy()
        c = df[credit_col].fillna(0.0).to_numpy(dtype=float).copy()

        # Step 1: one-sided lines. Ties (equal or both zero) become debits.
        is_credit = c > d
        d[is_credit] = 0.0
        c[~is_credit] = 0.0
        # A line with nothing on it would make an entry unbalanceable on that
        # side; give it a nominal debit so every line carries a value.
        empty = (d == 0.0) & (c == 0.0)
        d[empty] = 1.0

        single = len(group_by) == 1
        gseries = df[group_by[0]] if single else pd.MultiIndex.from_frame(df[group_by])
        gcodes, guniques = pd.factorize(gseries)

        # A double-entry transaction needs at least two lines. Reassign any
        # single-line group into a group that has room, rewriting the entry
        # key in-place so referential integrity survives and no line ever ends
        # up carrying both a debit and a credit.
        counts = np.bincount(gcodes, minlength=len(guniques)) if len(gcodes) else np.array([])
        lone = [g for g in range(len(counts)) if counts[g] == 1]
        hosts = [g for g in range(len(counts)) if counts[g] >= 2]
        if lone and hosts:
            key_col = group_by[0] if single else None
            for i, g in enumerate(lone):
                host = hosts[i % len(hosts)]
                row = int(np.where(gcodes == g)[0][0])
                gcodes[row] = host
                if single:
                    df.iloc[row, df.columns.get_loc(key_col)] = guniques[host]
                else:
                    for j, col in enumerate(group_by):
                        df.iloc[row, df.columns.get_loc(col)] = guniques[host][j]

        for g in range(gcodes.max() + 1 if len(gcodes) else 0):
            idx = np.where(gcodes == g)[0]
            if idx.size == 0:
                continue
            di = idx[d[idx] > 0]
            ci = idx[c[idx] > 0]
            # If a side is empty, split the present side into two sides. With
            # the lone-line repair above, every group here has >= 2 lines.
            if di.size == 0 or ci.size == 0:
                present = di if di.size else ci
                half = present[: max(1, present.size // 2)]
                if di.size == 0:
                    d[half], c[half] = c[half], 0.0
                else:
                    c[half], d[half] = d[half], 0.0
                di = idx[d[idx] > 0]
                ci = idx[c[idx] > 0]

            sd, sc = d[di].sum(), c[ci].sum()
            t = max(sd, sc)
            if sd > 0:
                d[di] = d[di] * (t / sd)
            if sc > 0:
                c[ci] = c[ci] * (t / sc)
            d[di] = np.round(d[di], decimals)
            c[ci] = np.round(c[ci], decimals)
            t_round = round(float(t), decimals)
            # Absorb rounding residual into the largest line on each side.
            d[di[np.argmax(d[di])]] += round(t_round - d[di].sum(), decimals)
            c[ci[np.argmax(c[ci])]] += round(t_round - c[ci].sum(), decimals)

        df[debit_col] = np.round(d, decimals)
        df[credit_col] = np.round(c, decimals)
        return df

    # Comparison operators reachable from inequality/col_range constraints.
    _OPS = {
        ">":  lambda a, b: a > b,
        ">=": lambda a, b: a >= b,
        "<":  lambda a, b: a < b,
        "<=": lambda a, b: a <= b,
    }

    def _apply_inequality_constraint(self, df: pd.DataFrame, constraint: Any) -> pd.DataFrame:
        """Enforce ``column_a <op> column_b`` on every row.

        action="drop" removes violating rows; action="cap" snaps column_a onto
        column_b so the inequality holds (works for numeric and datetime columns).
        Rows where either side is null are left untouched — the rule only governs
        fully-populated pairs.
        """
        a, b, op = constraint.column_a, constraint.column_b, constraint.operator
        if not a or not b or op not in self._OPS:
            warn(f"Constraint '{constraint.name}': needs column_a, column_b and a valid operator. Skipping.", ConformanceWarning)
            return df
        if a not in df.columns or b not in df.columns:
            warn(f"Constraint '{constraint.name}': column '{a}' or '{b}' not found. Skipping.", ConformanceWarning)
            return df

        col_a, col_b = df[a], df[b]
        both_present = col_a.notna() & col_b.notna()
        satisfied = self._OPS[op](col_a, col_b)
        violating = both_present & ~satisfied
        if not violating.any():
            return df

        if constraint.action == "drop":
            return df.loc[~violating].reset_index(drop=True)

        # cap (default): move column_a to the right side of column_b by a gap
        # drawn from the rows that already satisfy the rule, so the repaired
        # rows keep the column's real spread (a stay of a few nights, not a
        # pile of zero-length stays). A strict operator never lands on the
        # edge: the gap is at least one step (a day, a unit, a cent).
        df.loc[violating, a] = self._repair_inequality(col_a, col_b, satisfied & both_present,
                                                       violating, op)
        return df

    def _repair_inequality(self, col_a: pd.Series, col_b: pd.Series, ok: pd.Series,
                           bad: pd.Series, op: str) -> np.ndarray:
        is_time = pd.api.types.is_datetime64_any_dtype(col_b)
        is_int = pd.api.types.is_integer_dtype(col_b) and pd.api.types.is_integer_dtype(col_a)
        b_bad = col_b[bad]
        if is_time:
            gaps = (col_a[ok] - col_b[ok]).abs().dt.total_seconds().to_numpy()
            dates_only = bool((col_b.dropna().dt.normalize() == col_b.dropna()).all())
            step = 86400.0 if dates_only else 1.0
        else:
            gaps = (pd.to_numeric(col_a[ok]) - pd.to_numeric(col_b[ok])).abs().to_numpy(dtype=float)
            step = 1.0 if is_int else 0.01
        gaps = gaps[gaps > 0] if op in (">", "<") else gaps
        n = int(bad.sum())
        if len(gaps):
            g = self.rng.choice(gaps, n)
        else:
            g = np.zeros(n)
        if op in (">", "<"):
            g = np.maximum(g, step)
        sign = 1.0 if op in (">", ">=") else -1.0
        if is_time:
            if step == 86400.0:
                g = np.ceil(g / 86400.0) * 86400.0
            return (b_bad + pd.to_timedelta(sign * g, unit="s")).to_numpy()
        out = pd.to_numeric(b_bad).to_numpy(dtype=float) + sign * g
        # Stay inside the range column_a was generated in (a sale price never
        # goes negative to sit below its list price); where that range leaves
        # no room, fall back to the boundary itself.
        a_vals = pd.to_numeric(col_a, errors="coerce").dropna()
        if len(a_vals):
            lo, hi = float(a_vals.min()), float(a_vals.max())
            clipped = np.clip(out, lo, hi)
            bb = pd.to_numeric(b_bad).to_numpy(dtype=float)
            ok_after = {">": clipped > bb, ">=": clipped >= bb, "<": clipped < bb, "<=": clipped <= bb}[op]
            edge = bb + sign * (step if op in (">", "<") else 0.0)
            out = np.where(ok_after, clipped, edge)
        return np.round(out).astype(col_a.dtype) if is_int else out

    def _apply_col_range_constraint(self, df: pd.DataFrame, constraint: Any) -> pd.DataFrame:
        """Enforce ``low_column <= column <= high_column`` on every row.

        action="cap" (default) clips the middle column into the row's bounds;
        action="drop" removes rows that fall outside. Null bounds or values are
        left untouched.
        """
        col = constraint.column
        low, high = constraint.low_column, constraint.high_column
        if not col or not low or not high:
            warn(f"Constraint '{constraint.name}': needs column, low_column and high_column. Skipping.", ConformanceWarning)
            return df
        for c in (col, low, high):
            if c not in df.columns:
                warn(f"Constraint '{constraint.name}': column '{c}' not found. Skipping.", ConformanceWarning)
                return df

        mid, lo, hi = df[col], df[low], df[high]
        present = mid.notna() & lo.notna() & hi.notna()
        out_of_range = present & ((mid < lo) | (mid > hi))
        if not out_of_range.any():
            return df

        if constraint.action == "drop":
            return df.loc[~out_of_range].reset_index(drop=True)

        # cap (default): clip into [lo, hi] row-wise.
        df.loc[present, col] = mid[present].clip(lower=lo[present], upper=hi[present])
        return df

    def _domain_hour_weights(self) -> list:
        """Hour-of-day rhythm for human actions, by domain.

        - ecommerce/food: peaks lunch + evening
        - fintech/hr: business hours 9-5
        - gaming/social: evening + night heavy
        - default: mild daytime bias
        """
        domain = (self.config.domain or "").lower()

        if domain in ("ecommerce", "fooddelivery", "marketplace"):
            # Peaks: 11am-2pm lunch, 7pm-10pm evening
            return [1,1,1,1,1,1,2,3,5,7,9,12,13,12,10,8,7,10,14,15,12,8,4,2]
        if domain in ("fintech", "hr", "healthcare", "realestate"):
            # Business hours 8am-6pm
            return [1,1,1,1,1,2,4,8,14,16,16,15,13,15,16,14,12,8,5,3,2,2,1,1]
        if domain in ("gaming", "social"):
            # Evening/night heavy: 6pm-2am
            return [8,6,4,3,2,1,1,1,2,3,4,5,6,6,6,6,8,10,14,16,18,18,16,12]
        if domain in ("transport", "mobility", "rideshare", "taxi", "nightlife"):
            # Ride demand: a morning commute, an evening peak, and a long tail
            # past midnight; the trough is 4-6am, not midnight. Real taxi trips
            # do not follow a daytime-only rhythm.
            return [7,5,4,3,2,2,3,5,7,7,7,7,7,7,7,7,8,9,10,10,10,10,10,9]
        if domain in ("saas", "edtech"):
            # Workday with morning/afternoon bias
            return [1,1,1,1,1,2,4,9,14,16,15,13,12,14,15,13,11,8,5,4,3,2,2,1]
        # Generic mild daytime bias
        return [1,1,1,1,1,2,4,7,10,12,12,11,11,12,12,11,10,9,7,6,4,3,2,1]

    _PERSON_TABLE_RE = re.compile(
        r"(customer|user|buyer|client|guest|member|account|patient|shopper|passenger)",
        re.I)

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

    def _domain_weekend_factor(self) -> float:
        """Share of weekend activity kept, by domain. Work happens on
        weekdays; consumer activity dips less."""
        domain = (self.config.domain or "").lower()
        if domain in ("fintech", "hr", "healthcare", "realestate", "saas", "edtech"):
            return 0.5
        if domain in ("gaming", "social", "transport", "mobility", "rideshare", "taxi",
                      "nightlife"):
            return 1.0
        return 0.8

    def _parent_relative_times(self, params: dict[str, Any], table_data: pd.DataFrame | None,
                               size: int, table_name: str, column: Column, *,
                               date_only: bool) -> np.ndarray | None:
        """Times that follow each row's parent's time by a declared gap in days.

        ``relative_to`` names the parent's column (``"encounters.discharged_at"``),
        reached through the relationship from ``table_name`` to that parent,
        and ``min_delta_days`` up to, not including, ``max_delta_days`` bound
        the gap; ``delta_shape: "skewed"`` makes most gaps short. A ``date`` is
        its parent's calendar day plus the gap in days; a ``datetime`` takes
        the daily and weekly rhythm of its own mechanism within its gap, so it
        does not repeat its parent's time of day. ``latest`` bounds the result: a time the gap would carry
        past it lands at a uniform point before ``latest`` instead (see
        :meth:`_no_later_than`), so the data does not reach beyond its end and
        gathers no pile of rows there. Returns None when the column declares
        no parent time or the parent or the key is not available yet, so the
        column falls back to its declared range.
        """
        if "relative_to" not in params:
            return None
        try:
            rel_table, rel_col = params["relative_to"].split(".")
            relationship = next((rel for rel in self.config.relationships
                                 if rel.child_table == table_name
                                 and rel.parent_table == rel_table), None)
            parent_df = self.context.get(rel_table)
            if (relationship is None or table_data is None
                    or relationship.child_key not in table_data.columns
                    or parent_df is None or rel_col not in parent_df.columns):
                return None
            parent_times = parent_df.set_index(relationship.parent_key)[rel_col]
            base = pd.DatetimeIndex(pd.to_datetime(
                parent_times.reindex(table_data[relationship.child_key].values).values))
            if date_only:
                base = base.normalize()
            min_delta = params.get("min_delta_days", 0)
            max_delta = params.get("max_delta_days", 365)
            shifted = base + pd.to_timedelta(self._gap_days(params, min_delta, max_delta, size),
                                             unit="D")
        except Exception as e:  # noqa: BLE001 - falls back to the declared range with a warning
            warn(f"Failed to generate relative date: {e}. Falling back to random range.",
                 ConformanceWarning)
            return None
        earliest = base + pd.Timedelta(days=min_delta)
        where = f"{table_name}.{column.name}"
        if date_only:
            return self._no_later_than(shifted, earliest, base,
                                       params.get("latest"), date_only=True,
                                       where=where, parent=params["relative_to"]).values
        latest = base + pd.Timedelta(days=max(max_delta - 1, min_delta))
        if earliest.notna().any():
            shaped = self._shape_activity_times(
                shifted, table_name, column, earliest.min(), latest.max(), date_only=False)
            shifted = shaped.where((shaped >= earliest) & (shaped <= latest), shifted)
        return self._no_later_than(shifted, earliest, base, params.get("latest"),
                                   date_only=False, where=where,
                                   parent=params["relative_to"]).values

    def _no_later_than(self, times: pd.DatetimeIndex, earliest: pd.DatetimeIndex,
                       base: pd.DatetimeIndex, latest: Any, *, date_only: bool,
                       where: str, parent: str) -> pd.DatetimeIndex:
        """``times`` with each one past ``latest`` moved to a uniform point before it.

        ``base`` is the time each row follows: its parent's (``relative_to``)
        or its own row's (``after_column``), named by ``parent``. A row lands
        between its earliest time and ``latest``; one whose earliest time is
        itself past ``latest`` (a base within the minimum gap of it) lands
        between its base and ``latest``, so only those rows have their gap
        shortened. A row whose base is past ``latest`` keeps its time, since
        no time after its base can hold. A ``ConformanceWarning`` counts the
        rows of each kind. Whole seconds, or whole days for a ``date``, which
        counts from its base's calendar day and compares that day with the
        bound's.
        """
        if latest is None:
            return times
        second = 1_000_000_000
        bound = pd.Timestamp(latest).as_unit("ns")
        bound = bound.normalize() if date_only else bound
        times, earliest, base = times.as_unit("ns"), earliest.as_unit("ns"), base.as_unit("ns")
        if date_only:
            base = base.normalize()
        over = np.asarray((times > bound) & (base <= bound), dtype=bool)
        _warn_latest_misses(times, earliest, base, bound, over, date_only=date_only,
                            where=where, parent=parent)
        if not over.any():
            return times
        start = np.where(earliest[over].asi8 <= bound.value, earliest[over].asi8,
                         base[over].asi8)
        room = bound.value - start
        landing = start + (np.floor(room * self.rng.random(int(over.sum())) / second)
                           .astype(np.int64) * second)
        values = times.asi8.copy()
        values[over] = landing
        moved = pd.DatetimeIndex(values.view("datetime64[ns]"))
        return moved.normalize() if date_only else moved

    def _gap_days(self, params: dict[str, Any], low: int, high: int, size: int) -> np.ndarray:
        """Whole-day gaps from ``low`` up to, not including, ``high``.

        Uniform by default; ``delta_shape: "skewed"`` makes most gaps short
        and a few long, as the wait for a claim's decision or a delivery is.
        """
        if params.get("delta_shape") == "skewed":
            span = max(high - 1 - low, 1)
            return low + np.minimum(np.floor(self.rng.exponential(span / 4.0, size)),
                                    span).astype(int)
        return self.rng.integers(low, high, size=size)

    def _after_column_times(self, params: dict[str, Any], table_data: Optional[pd.DataFrame],
                            size: int, table_name: str, column: Column, *,
                            date_only: bool) -> Optional[np.ndarray]:
        """Times that follow a same-row base column by a declared gap in days.

        ``after_column`` names the base (a claim is resolved after it was
        filed), ``min_delta_days`` and ``max_delta_days`` bound the gap, and
        ``delta_shape: "skewed"`` makes most gaps short and a few long. The
        derived moment takes the weekly and daily rhythm of its own mechanism
        wherever that keeps it within the gap; a row the rhythm would carry
        outside keeps the plain shifted moment. A ``date`` is its base's
        calendar day plus the gap in days, whatever time of day the base
        carried; a ``datetime`` keeps a time of day.
        ``latest`` bounds the result as it does a time ``relative_to`` its
        parent's (see :meth:`_no_later_than`).
        Returns None when the column declares no base or the base is not
        generated yet, so the column falls back to its declared range.
        """
        base_col = str(params.get("after_column") or "")
        if not base_col or table_data is None or base_col not in table_data.columns:
            return None
        min_delta = params.get("min_delta_days", 1)
        max_delta = params.get("max_delta_days", 30)
        deltas = self._gap_days(params, min_delta, max_delta + 1, size)
        base = pd.DatetimeIndex(pd.to_datetime(table_data[base_col], errors="coerce"))
        if date_only:
            base = base.normalize()
        shifted = base + pd.to_timedelta(deltas, unit="D")
        earliest = base + pd.Timedelta(days=min_delta)
        latest = base + pd.Timedelta(days=max_delta)
        if earliest.notna().any():
            shaped = self._shape_activity_times(
                shifted, table_name, column, earliest.min(), latest.max(), date_only=date_only)
            shifted = shaped.where((shaped >= earliest) & (shaped <= latest), shifted)
        shifted = self._no_later_than(pd.DatetimeIndex(shifted), pd.DatetimeIndex(earliest), base,
                                      params.get("latest"), date_only=date_only,
                                      where=f"{table_name}.{column.name}", parent=base_col)
        if params.get("max_date") == "today":
            today = pd.Timestamp.now().normalize()
            shifted = shifted.where(~(shifted > today), today)
        if date_only:
            return pd.DatetimeIndex(shifted).normalize().values
        return pd.DatetimeIndex(shifted).values

    def _shape_activity_times(
        self,
        values: pd.DatetimeIndex,
        table_name: str,
        column: Column,
        start: pd.Timestamp,
        end: pd.Timestamp,
        *,
        date_only: bool,
    ) -> pd.DatetimeIndex:
        """Give generated timestamps the weekly and daily rhythm of their
        mechanism (see :mod:`misata.temporal_profiles`).

        Uniform draws make 3am as busy as noon and Sunday as busy as
        Tuesday, two of the fastest tells of generated data. Rows that the
        weekend shift would push outside the declared range keep their
        original day. Curve time columns are left alone, because moving a
        row across a period boundary would break the declared aggregate;
        ``time_profile: "uniform"`` opts out.
        """
        from dataclasses import replace

        from misata.temporal_profiles import (
            HUMAN_ACTION, apply_temporal_profile, classify_temporal, damp_weekends)

        params = column.distribution_params or {}
        if params.get("time_profile") == "uniform" or len(values) == 0:
            return values
        curve_cols = {getattr(c, "time_column", None)
                      for c in list(getattr(self.config, "outcome_curves", None) or [])
                      + list(getattr(self.config, "rate_curves", None) or [])
                      if getattr(c, "table", None) == table_name}
        if column.name in curve_cols:
            return values
        profile = classify_temporal(column.name, table_name)
        if profile is HUMAN_ACTION:
            wf = self._domain_weekend_factor()
            # Support desks, B2B work and office tools are weekday businesses
            # whatever the store's own domain is: tickets thin out at weekends.
            if re.search(r"ticket|support|incident|helpdesk|case|timesheet|meeting",
                         table_name.lower()):
                wf = min(wf, 0.45)
            profile = replace(profile, weekend_factor=wf)
        # Learned rhythms (from mimic, or declared) replace the name-guessed ones.
        hour_w = params.get("hour_weights")
        weekday_w = params.get("weekday_weights")
        hour_w = hour_w if isinstance(hour_w, (list, tuple)) and len(hour_w) == 24 else None
        weekday_w = (weekday_w if isinstance(weekday_w, (list, tuple)) and len(weekday_w) == 7
                     else None)
        if hour_w is not None:
            profile = replace(profile, hour_weights=list(hour_w))
        if weekday_w is not None:
            profile = replace(profile, weekend_factor=1.0)
        values = pd.DatetimeIndex(values)
        if date_only:
            if profile.date_only:
                return values
            shaped = damp_weekends(values, profile.weekend_factor, self.rng)
        else:
            shaped = apply_temporal_profile(
                values, profile, self.rng,
                domain_hour_weights=self._domain_hour_weights())
        if weekday_w is not None:
            # Move each row to a weekday drawn from the declared shares,
            # within its own week, so the date range barely moves.
            w = np.asarray(weekday_w, dtype=float)
            if w.sum() > 0:
                target = self.rng.choice(7, size=len(shaped), p=w / w.sum())
                shift = target - np.asarray(shaped.dayofweek)
                shaped = shaped + pd.to_timedelta(shift, unit="D")
        lo = pd.Timestamp(start).normalize()
        hi = pd.Timestamp(end)
        if hi.normalize() == hi:
            hi = hi + pd.Timedelta(days=1) - pd.Timedelta(seconds=1)
        out_of_range = (shaped < lo) | (shaped > hi)
        if out_of_range.any():
            shaped = shaped.where(~out_of_range, values)
        return shaped

    def _add_realistic_time(
        self,
        dates: pd.DatetimeIndex,
        table_name: str,
        size: int,  # noqa: ARG002 — kept for call-site compatibility
        column_name: str = "",
    ) -> pd.DatetimeIndex:
        """Shape datetimes with the temporal profile their semantics demand."""
        from misata.temporal_profiles import apply_temporal_profile, classify_temporal

        profile = classify_temporal(column_name, table_name)
        return apply_temporal_profile(
            dates, profile, self.rng, domain_hour_weights=self._domain_hour_weights()
        )

    def _apply_anomalies(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """Inject statistical outliers into columns that declare ``anomaly_rate``.

        For numeric columns: injects values 3–6 standard deviations from the
        column mean, randomly positive or negative direction.
        For categorical columns: replaces values with an ``"__anomaly__"``
        sentinel that downstream systems can detect and handle.

        Usage in schema::

            Column(name="price", type="float", distribution_params={
                "distribution": "lognormal", "mu": 4.0, "sigma": 0.8,
                "anomaly_rate": 0.02,   # 2 % of rows get outlier values
            })
        """
        columns = self.config.columns.get(table_name, [])
        for col in columns:
            rate = col.distribution_params.get("anomaly_rate", 0.0)
            if rate <= 0 or col.name not in df.columns:
                continue
            n = len(df)
            mask = self.rng.random(n) < rate
            if not mask.any():
                continue
            series = df[col.name]
            if pd.api.types.is_numeric_dtype(series):
                mean = float(series.mean())
                std  = float(series.std()) or 1.0
                magnitude = self.rng.uniform(3.0, 6.0, size=mask.sum())
                direction = self.rng.choice([-1, 1], size=mask.sum())
                df.loc[mask, col.name] = mean + direction * magnitude * std
            else:
                df.loc[mask, col.name] = "__anomaly__"
        return df

    # ------------------------------------------------------------------
    # Feature 5: Hierarchical cluster / ICC effects
    # ------------------------------------------------------------------

    def _apply_cluster_effects(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """Apply per-parent-entity random intercepts (hierarchical ICC model).

        Defined on the PARENT table via ``__cluster_effect__``:

            __cluster_effect__:
              affects_table: visits
              affects_columns:
                hba1c:
                  icc: 0.12          # intraclass correlation coefficient
                  sd_total: 1.5      # optional; used to derive sd_between if not given
                  sd_between: 0.52   # std-dev of entity-level random intercepts
                systolic_bp:
                  icc: 0.18
                  sd_total: 18.0

        For each declared column the method:
          1. Looks up the FK from ``table_name`` → parent.
          2. Draws one random intercept per parent entity from N(0, sd_between).
          3. Adds that intercept to every child row belonging to that entity.

        ICC relationship: sd_between = sqrt(icc) * sd_total.
        Provide either sd_between directly or both icc + sd_total.
        """
        for parent_table in self.config.tables:
            spec = parent_table.cluster_effect
            if not spec or spec.get("affects_table") != table_name:
                continue
            col_specs = spec.get("affects_columns") or {}
            # Find FK from child → parent
            rel = next(
                (r for r in self.config.relationships
                 if r.child_table == table_name and r.parent_table == parent_table.name),
                None,
            )
            if rel is None or rel.child_key not in df.columns:
                continue
            parent_df = self.context.get(parent_table.name)
            if parent_df is None:
                continue
            entity_ids = df[rel.child_key].unique()

            for col_name, col_spec in col_specs.items():
                if col_name not in df.columns:
                    continue
                col_numeric = pd.to_numeric(df[col_name], errors="coerce")
                if col_numeric.isna().all():
                    continue
                if "sd_between" in col_spec:
                    sd_between = float(col_spec["sd_between"])
                else:
                    icc = float(col_spec.get("icc", 0.10))
                    sd_total = float(col_spec.get("sd_total", col_numeric.std() or 1.0))
                    sd_between = np.sqrt(icc) * sd_total

                # One random intercept per parent entity
                intercepts = {
                    eid: float(self.rng.normal(0, sd_between))
                    for eid in entity_ids
                }
                entity_intercept = df[rel.child_key].map(intercepts)
                original_dtype = df[col_name].dtype
                shifted = (col_numeric + entity_intercept).values
                if pd.api.types.is_integer_dtype(original_dtype):
                    shifted = np.round(shifted).astype(original_dtype)
                df[col_name] = shifted

        return df

    def _apply_correlations(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """Re-rank numeric columns to achieve declared Pearson correlations.

        Uses the Iman-Conover method: generate a correlated normal copula,
        then re-order each column's *existing* values to match the target
        rank structure.  This preserves marginal distributions exactly while
        imposing the requested correlation structure.

        Declared via ``Table.correlations``:
            correlations=[{"col_a": "age", "col_b": "salary", "r": 0.65}]
        """
        table_obj = next((t for t in self.config.tables if t.name == table_name), None)
        if table_obj is None or not table_obj.correlations:
            return df

        # Collect all unique numeric columns involved in correlation specs
        involved: set[str] = set()
        for spec in table_obj.correlations:
            involved.add(spec["col_a"])
            involved.add(spec["col_b"])
        involved = {c for c in involved if c in df.columns and pd.api.types.is_numeric_dtype(df[c])}
        if len(involved) < 2:
            return df

        # A column that is BOTH correlated and an outcome-curve target gets
        # blockwise Iman-Conover: values are re-ranked only WITHIN each time
        # period bucket, a sum-preserving permutation, so the exact per-period
        # curve targets survive while the declared correlation is approximated
        # globally (slightly attenuated by the between-period structure).
        curve_col_meta: Dict[str, tuple] = {
            oc.column: (
                getattr(oc, "time_column", "date"),
                getattr(oc, "time_unit", "month"),
            )
            for oc in (getattr(self.config, "outcome_curves", None) or [])
            if getattr(oc, "table", None) == table_name
        }

        cols = sorted(involved)
        n = len(df)

        # Build target correlation matrix
        idx = {c: i for i, c in enumerate(cols)}
        k = len(cols)
        target_corr = np.eye(k)
        for spec in table_obj.correlations:
            a, b, r = spec["col_a"], spec["col_b"], float(spec["r"])
            if a in idx and b in idx:
                i, j = idx[a], idx[b]
                target_corr[i, j] = r
                target_corr[j, i] = r

        # Cholesky decomposition of target correlation matrix.
        # If the matrix is not positive-definite (over-specified or conflicting
        # pairwise entries), attempt nearest-PD repair via eigenvalue clipping
        # before giving up so the user still gets approximate correlations.
        try:
            L = np.linalg.cholesky(target_corr)
        except np.linalg.LinAlgError:
            try:
                vals, vecs = np.linalg.eigh(target_corr)
                vals = np.clip(vals, 1e-8, None)   # clip negative eigenvalues
                target_corr_pd = vecs @ np.diag(vals) @ vecs.T
                # Re-normalise to a true correlation matrix (diag = 1)
                d = np.sqrt(np.diag(target_corr_pd))
                target_corr_pd = target_corr_pd / np.outer(d, d)
                L = np.linalg.cholesky(target_corr_pd)
                warn(
                    f"Table '{table_name}': correlation matrix was not positive-definite "
                    "(conflicting or over-specified pairwise targets). Applied nearest-PD "
                    "repair — realized correlations will be close but not exact.",
                    ConformanceWarning,
                )
            except np.linalg.LinAlgError:
                warn(
                    f"Table '{table_name}': correlation matrix could not be repaired. "
                    "Correlations skipped for this table.",
                    ConformanceWarning,
                )
                return df

        # Generate correlated standard normals
        Z = self.rng.standard_normal((k, n))
        correlated = (L @ Z).T  # shape (n, k)

        # Iman-Conover: re-order each column's values to match the rank of the correlated normals
        for i, col in enumerate(cols):
            # Curve-governed column: sum-preserving blockwise re-rank.
            meta = curve_col_meta.get(col)
            if meta is not None:
                time_col, time_unit = meta
                if time_col in df.columns:
                    freq = {"day": "D", "week": "W", "month": "M",
                            "quarter": "Q", "year": "Y"}.get(str(time_unit), "M")
                    try:
                        buckets = pd.to_datetime(df[time_col], errors="coerce").dt.to_period(freq)
                    except Exception:  # noqa: BLE001 - a time column that cannot be bucketed is not re-ranked by period
                        buckets = None
                    if buckets is not None and buckets.notna().any():
                        col_vals = df[col].values.copy()
                        for _, bucket_idx in df.groupby(buckets, dropna=False).indices.items():
                            if len(bucket_idx) < 2:
                                continue
                            block_sorted = np.sort(col_vals[bucket_idx])
                            block_ranks = np.argsort(np.argsort(correlated[bucket_idx, i]))
                            col_vals[bucket_idx] = block_sorted[block_ranks]
                        df[col] = col_vals
                        continue
            original = df[col].values.copy()
            target_ranks = np.argsort(np.argsort(correlated[:, i]))
            sorted_original = np.sort(original)
            df[col] = sorted_original[target_ranks]

        return df

    # ------------------------------------------------------------------
    # Stratified profiles (#6)
    # ------------------------------------------------------------------

    def _generate_column_with_profiles(
        self,
        column: Column,
        profiles: list,
        base_params: dict,
        table_data: pd.DataFrame,
        size: int,
    ) -> np.ndarray:
        """Generate values from different distributions per subgroup.

        Each profile carries a ``when`` expression (evaluated with
        ``DataFrame.eval``) and any distribution params that override the
        column's top-level params for matching rows.  Rows that match no
        profile fall back to the base distribution.
        """
        result = np.empty(size, dtype=object)
        result[:] = np.nan
        remaining = np.ones(size, dtype=bool)

        for profile in profiles:
            when = profile.get("when", "")
            if when:
                try:
                    mask = table_data.eval(when).values.astype(bool)
                except Exception:  # noqa: BLE001 - pandas eval of a user expression can raise anything
                    mask = np.zeros(size, dtype=bool)
            else:
                mask = np.ones(size, dtype=bool)

            mask = mask & remaining
            n = int(mask.sum())
            if n == 0:
                continue

            # Build a temporary column spec merging base params with profile overrides
            merged = {**base_params, **{k: v for k, v in profile.items() if k != "when"}}
            merged.pop("profiles", None)
            from misata.schema import Column as _Col
            temp_col = _Col(
                name=column.name,
                type=column.type,
                distribution_params=merged,
                unique=False,
            )
            vals = self.generate_column(column.name + "__profile__", temp_col, n, table_data[mask].reset_index(drop=True))
            result[mask] = vals
            remaining = remaining & ~mask

        # Fallback for unmatched rows
        n_rem = int(remaining.sum())
        if n_rem > 0:
            fallback_params = {k: v for k, v in base_params.items() if k != "profiles"}
            from misata.schema import Column as _Col
            fallback_col = _Col(
                name=column.name,
                type=column.type,
                distribution_params=fallback_params,
                unique=False,
            )
            vals = self.generate_column(column.name + "__fallback__", fallback_col, n_rem)
            result[remaining] = vals

        # Cast to a sensible dtype
        try:
            if column.type in ("int",):
                return result.astype(float).astype("Int64")
            elif column.type in ("float",):
                return result.astype(float)
            elif column.type == "boolean":
                return result.astype(bool)
        except (TypeError, ValueError, OverflowError):
            pass
        return result

    # ------------------------------------------------------------------
    # null_rate / nullable — applied last so statistical passes see values
    # ------------------------------------------------------------------

    def _apply_null_rates(
        self, df: pd.DataFrame, table_name: str, extra_protected: set[str] | None = None,
    ) -> pd.DataFrame:
        """Honour each column's explicit ``null_rate``.

        Nulls are only injected when a column declares an explicit ``null_rate``
        > 0. ``nullable: true`` alone never introduces nulls: it defaults to
        true for every dict-schema column, so treating it as "inject ~5%" would
        silently riddle every column with missing values. Set ``null_rate`` to
        control missingness explicitly (or use ``__noise__`` for table-wide
        rates).

        Primary-key and unique columns are always skipped. Foreign keys are
        skipped too, with one exception: a foreign key declared BOTH
        ``nullable`` and with an explicit ``null_rate`` is an *optional*
        reference, and a null there is an absent reference rather than a broken
        one. A self-referential hierarchy needs it: with no nulls possible, no
        row can be a root, so the hierarchy would be forced to contain a cycle.

        ``extra_protected`` covers columns a caller knows must stay exactly
        as generated regardless of any declared null_rate -- currently only
        an exact-outcome-curve fact table's own constrained columns (see
        ``_generate_fact_table``), where a null would silently break the
        aggregate target this whole code path exists to guarantee.
        """
        pk_cols = {
            c.name for c in self.config.get_columns(table_name)
            if c.name == "id" or getattr(c, "unique", False)
        }
        optional_fk = {
            c.name for c in self.config.get_columns(table_name)
            if c.nullable and (c.distribution_params or {}).get("null_rate")
        }
        fk_cols = {
            r.child_key for r in self.config.relationships
            if r.child_table == table_name and r.child_key not in optional_fk
        }
        protected = pk_cols | fk_cols | (extra_protected or set())

        # Rows a `when_then ... not_null` protects must survive this pass. It
        # runs after `apply_constraints`, so a null rate must not empty a
        # timestamp that a row's own status is declared to require. The two are
        # jointly satisfiable whenever the rate fits in the unprotected rows,
        # so the answer is to satisfy both rather than to refuse either.
        keep_filled = self._when_then_protected_rows(df, table_name)

        for col in self.config.get_columns(table_name):
            if col.name not in df.columns or col.name in protected:
                continue
            params = col.distribution_params
            null_rate = params.get("null_rate")
            # Only apply explicit null_rate — nullable=True is the default for
            # all columns and should not silently introduce nulls unless the
            # user explicitly declares a rate.
            if null_rate is None:
                continue
            null_rate = float(null_rate)
            if null_rate <= 0:
                continue
            mask = pd.Series(self.rng.random(len(df)) < null_rate, index=df.index)
            keep = keep_filled.get(col.name)
            if keep is not None and keep.any():
                room = int((~keep).sum())
                wanted = int(round(null_rate * len(df)))
                if wanted > room:
                    warn(
                        f"Column '{table_name}.{col.name}': null_rate="
                        f"{null_rate:g} asks for {wanted} nulls but a declared "
                        f"when_then requires {int(keep.sum())} rows to stay "
                        f"filled, leaving room for {room}. The when_then wins; "
                        f"lower null_rate to {room / max(len(df), 1):.2f} or "
                        f"below to make both hold.",
                        ConformanceWarning,
                    )
                mask = mask & ~keep
            _null_column(df, col.name, mask)
        return df

    def _when_then_protected_rows(
        self, df: pd.DataFrame, table_name: str
    ) -> Dict[str, pd.Series]:
        """Rows whose value a declared ``when_then ... not_null`` requires.

        Keyed by the governed column, so the nulling pass can exclude them.
        """
        out: Dict[str, pd.Series] = {}
        table = self.config.get_table(table_name)
        for c in (getattr(table, "constraints", None) or []):
            if c.type != "when_then" or getattr(c, "then", None) != "not_null":
                continue
            when_col = getattr(c, "when_column", None)
            then_col = getattr(c, "then_column", None)
            if not when_col or not then_col:
                continue
            if when_col not in df.columns or then_col not in df.columns:
                continue
            op = getattr(c, "when_op", "==")
            val = getattr(c, "when_value", None)
            series = df[when_col]
            if op == "==":
                m = series == val
            elif op == "!=":
                m = series != val
            elif op == "in":
                m = series.isin(val if isinstance(val, (list, tuple, set)) else [val])
            elif op == "not_in":
                m = ~series.isin(val if isinstance(val, (list, tuple, set)) else [val])
            else:
                continue
            m = m.fillna(False)
            out[then_col] = (out[then_col] | m) if then_col in out else m
        return out

    # ------------------------------------------------------------------
    # Informative missingness (#3): MAR / conditional null
    # ------------------------------------------------------------------

    def _apply_informative_missingness(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """Apply Missing-At-Random (MAR) and conditional null patterns.

        Column spec:
            missing_if:
              predictor: hba1c_baseline          # another column in the same row
              relationship: higher_increases_probability   # or lower_increases_probability
              base_rate: 0.05                    # null rate when predictor is at its median
              max_rate: 0.40                     # null rate at the extreme of the predictor
              mechanism: MAR                     # MAR (default) or MCAR

        The probability of a null scales linearly from ``base_rate`` at the
        predictor's 10th-percentile to ``max_rate`` at its 90th-percentile
        (or reversed for ``lower_increases_probability``).

        Also handles the simpler conditional form:
            null_when: "status == 'inactive'"   # pandas eval expression
        """
        columns = self.config.columns.get(table_name, [])
        for col in columns:
            params = col.distribution_params

            # --- null_when: simple boolean expression ---
            null_when = params.get("null_when")
            if null_when and col.name in df.columns:
                try:
                    mask = df.eval(null_when).values.astype(bool)
                    _null_column(df, col.name, pd.Series(mask, index=df.index))
                except Exception:  # noqa: BLE001 - pandas eval of a user expression can raise anything
                    pass

            # --- missing_if: MAR ---
            spec = params.get("missing_if")
            if not spec or col.name not in df.columns:
                continue
            predictor = spec.get("predictor")
            if not predictor or predictor not in df.columns:
                continue

            mechanism = spec.get("mechanism", "MAR").upper()
            base_rate = float(spec.get("base_rate", 0.05))
            max_rate = float(spec.get("max_rate", 0.30))
            rel = spec.get("relationship", "higher_increases_probability")

            if mechanism == "MNAR":
                # Missing Not At Random: null probability tied to the column's
                # own (unobserved) value. Generate the values, scale null prob
                # against the column itself, then null the selected rows.
                own_vals = pd.to_numeric(df[col.name], errors="coerce")
                p10 = float(own_vals.quantile(0.10))
                p90 = float(own_vals.quantile(0.90))
                rng_width = p90 - p10 if p90 > p10 else 1.0
                normed = ((own_vals - p10) / rng_width).clip(0, 1)
                if rel == "lower_increases_probability":
                    normed = 1.0 - normed
                null_probs = base_rate + (max_rate - base_rate) * normed
                draw = pd.Series(self.rng.random(len(df)), index=df.index)
                _null_column(df, col.name, draw < null_probs)
                continue

            # MAR: null probability tied to an observed predictor column
            pred_vals = pd.to_numeric(df[predictor], errors="coerce")
            nan_pred_mask = pred_vals.isna()

            p10 = float(pred_vals.quantile(0.10))
            p90 = float(pred_vals.quantile(0.90))
            rng_width = p90 - p10 if p90 > p10 else 1.0

            normed = ((pred_vals - p10) / rng_width).clip(0, 1)
            if rel == "lower_increases_probability":
                normed = 1.0 - normed

            null_probs = base_rate + (max_rate - base_rate) * normed
            # Rows where predictor is NaN have no information → use base_rate
            null_probs[nan_pred_mask] = base_rate
            draw = pd.Series(self.rng.random(len(df)), index=df.index)
            _null_column(df, col.name, draw < null_probs)

        return df

    # ------------------------------------------------------------------
    # Exact incidence control (#4)
    # ------------------------------------------------------------------

    def _apply_exact_incidence(self, df: pd.DataFrame, table_name: str,
                               row_offset: Optional[int] = None) -> pd.DataFrame:
        """Replace probabilistic boolean/categorical incidence with exact counts.

        Column spec (boolean example):
            is_adverse_event:
              type: boolean
              exact_incidence:
                mode: exact
                rate: 0.22                     # 22% of rows become True
                group_by: arm                  # optional: apply per group
                rates:                         # optional: per-group rates
                  placebo: 0.15
                  low_dose: 0.22
                  high_dose: 0.08

        Under ``mode: exact`` the engine assigns True to exactly
        ``round_half_up(rows * rate)`` rows of the table (ties round up) and
        distributes them randomly.  The remaining rows are always False.
        The total is split over the batches by largest remainder, so each
        batch holds within one of ``rate * batch_rows`` and the table total
        does not depend on the batch size.  With ``group_by`` and ``rates``
        each group's total is ``round_half_up(group_rows * rate)``.  This eliminates
        Bernoulli sampling noise so the generated dataset is auditable
        against its own spec.
        """
        columns = self.config.columns.get(table_name, [])
        for col in columns:
            spec = col.distribution_params.get("exact_incidence")
            if not spec or spec.get("mode", "probabilistic") != "exact":
                continue
            if col.name not in df.columns:
                continue

            group_by = spec.get("group_by")
            global_rate = float(spec.get("rate", 0.5))
            per_group_rates: dict = spec.get("rates", {})

            if group_by and group_by in df.columns and per_group_rates:
                values = np.zeros(len(df), dtype=bool)
                for grp, rate in per_group_rates.items():
                    idx = np.where(df[group_by].astype(str) == str(grp))[0]
                    key = (table_name, "exact_incidence", col.name, str(grp))
                    n_true = self._cumulative_quota(key, float(rate), len(idx))
                    if n_true > 0:
                        chosen = self.rng.choice(len(idx), size=n_true, replace=False)
                        values[idx[chosen]] = True
                df[col.name] = values
            else:
                n = len(df)
                key_all = (table_name, "exact_incidence", col.name)
                n_true = self._batch_quota(key_all, table_name, global_rate, n, row_offset)
                values = np.zeros(n, dtype=bool)
                chosen = self.rng.choice(n, size=n_true, replace=False)
                values[chosen] = True
                df[col.name] = self.rng.permutation(values)

        return df

    # ------------------------------------------------------------------
    # Temporal / AR(1) time series (#1)
    # ------------------------------------------------------------------

    def _apply_time_series_columns(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """Generate within-entity autocorrelated sequences for longitudinal data.

        Column spec:
            hba1c:
              type: float
              time_series:
                entity_id: patient_id          # groups rows into per-entity series
                order_by: visit_number         # sort key within each entity
                model: AR1                     # AR1 | linear_trend | random_walk | mean_reversion
                phi: 0.72                      # AR(1) autocorrelation coefficient
                noise_std: 0.30               # per-step noise std-dev
                anchor_column: hba1c_baseline  # starting value column (same table or @parent.col)
                trend:
                  slope_mean: -0.08            # mean slope per step
                  slope_std: 0.02              # per-entity slope variability

        The column must already exist in ``df`` (seeded from its base
        distribution).  This pass re-writes its values to follow the declared
        autocorrelation structure within each entity group.
        """
        columns = self.config.columns.get(table_name, [])
        for col in columns:
            spec = col.distribution_params.get("time_series")
            if not spec or col.name not in df.columns:
                continue

            entity_id = spec.get("entity_id")
            order_by = spec.get("order_by")
            model = spec.get("model", "AR1").upper()
            phi = float(spec.get("phi", 0.7))
            noise_std = float(spec.get("noise_std", 0.3))
            anchor_col = spec.get("anchor_column")
            trend_spec = spec.get("trend", {})
            slope_mean = float(trend_spec.get("slope_mean", 0.0))
            slope_std = float(trend_spec.get("slope_std", 0.0))

            if not entity_id or entity_id not in df.columns:
                continue

            result = df[col.name].astype(float).copy()

            for entity, grp_idx in df.groupby(entity_id).groups.items():
                grp = df.loc[grp_idx].copy()
                if order_by and order_by in grp.columns:
                    grp = grp.sort_values(order_by)
                    grp_idx = grp.index

                n = len(grp)
                if n == 0:
                    continue

                # Starting value: anchor column if present, else first generated value
                if anchor_col and anchor_col in grp.columns:
                    x0 = float(grp[anchor_col].iloc[0])
                else:
                    x0 = float(result.loc[grp_idx[0]])

                # Per-entity slope (for trend models)
                slope = float(self.rng.normal(slope_mean, slope_std)) if slope_std > 0 else slope_mean

                series = np.empty(n)
                series[0] = x0
                noise = self.rng.normal(0, noise_std, size=n)

                if model in ("AR1", "AUTOREGRESSIVE"):
                    for i in range(1, n):
                        series[i] = phi * series[i - 1] + (1 - phi) * x0 + slope * i + noise[i]
                elif model == "LINEAR_TREND":
                    for i in range(n):
                        series[i] = x0 + slope * i + noise[i]
                elif model == "RANDOM_WALK":
                    for i in range(1, n):
                        series[i] = series[i - 1] + noise[i]
                elif model == "MEAN_REVERSION":
                    mean_level = float(spec.get("mean_level", x0))
                    for i in range(1, n):
                        series[i] = series[i - 1] + phi * (mean_level - series[i - 1]) + noise[i]
                else:
                    series = result.loc[grp_idx].values

                result.loc[grp_idx] = series

            df[col.name] = result

        return df

    # ------------------------------------------------------------------
    # State machine (#9)
    # ------------------------------------------------------------------

    def _fix_self_referential_temporal(
        self, df: pd.DataFrame, table_name: str
    ) -> pd.DataFrame:
        """A row in a self-referential hierarchy cannot predate its own parent.

        :meth:`_fix_cross_table_temporal` deliberately skips self-references,
        because the parent is in the same frame and a naive pass could chase its
        own tail. That left an org created before the org it nests inside, which
        the Warren suite found 20 times.

        Safe here because :meth:`_generate_self_referential_fk` only ever points
        backwards in insertion order: one forward sweep in that order is a
        topological order, so a parent is already final by the time its children
        are read.
        """
        rels = [r for r in self.config.relationships
                if r.child_table == table_name and r.parent_table == table_name]
        if not rels:
            return df
        for rel in rels:
            if rel.child_key not in df.columns or rel.parent_key not in df.columns:
                continue
            dt_cols = [c for c in df.columns
                       if pd.api.types.is_datetime64_any_dtype(df[c])]
            if not dt_cols:
                continue
            anchor = dt_cols[0]
            pos = {k: i for i, k in enumerate(df[rel.parent_key].to_numpy())}
            stamps = df[anchor].to_numpy(dtype="datetime64[ns]").astype("int64")
            parents = df[rel.child_key].to_numpy()
            one_day = 86_400_000_000_000
            moved = 0
            for i in range(len(df)):
                p = parents[i]
                if p is None or (isinstance(p, float) and np.isnan(p)):
                    continue
                j = pos.get(p)
                if j is None or j == i:
                    continue
                if stamps[i] < stamps[j]:
                    stamps[i] = stamps[j] + one_day
                    moved += 1
            if moved:
                df[anchor] = stamps.astype("datetime64[ns]")
        return df

    def _fix_cross_table_temporal(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """A child row's events cannot predate the parent it belongs to.

        An order cannot be placed before the customer signed up; a review
        cannot be written before the order it reviews. Generated independently,
        a child's timestamps have no knowledge of the parent's, so ~40% of rows
        land before their parent exists and the first temporal JOIN exposes it.

        For each FK parent, the parent's earliest timestamp (its "birth", the
        row-wise minimum over the parent's datetime columns) is looked up per
        child row. Every child row whose earliest timestamp precedes that birth
        is shifted forward by a single per-row delta applied to ALL of its
        datetime columns, which enforces causality while preserving the row's
        internal ordering and gaps. Columns with an explicit parent-relative
        derivation (``relative_to``/``after_column``) are left untouched.
        """
        rels = [r for r in self.config.relationships if r.child_table == table_name]
        if not rels:
            return df

        def _dt_cols(frame, names):
            out = []
            for c in names:
                if c in frame.columns and pd.api.types.is_datetime64_any_dtype(frame[c]):
                    out.append(c)
            return out

        col_params = {
            c.name: (c.distribution_params or {})
            for c in self.config.columns.get(table_name, [])
        }
        # Child date columns eligible to be shifted (skip explicitly derived).
        child_dt = [
            c for c in _dt_cols(df, df.columns)
            if not any(k in col_params.get(c, {})
                       for k in ("relative_to", "after_column", "formula", "depends_on"))
        ]
        if not child_dt:
            return df

        # A row's birth is its earliest causal date. Lifecycle and ingest
        # timestamps are consequences of the row, so they move with the shift
        # but never define how far it must go.
        derived = self._derived_time_columns(table_name)
        causal_dt = [c for c in child_dt if c not in derived] or child_dt
        child_min = df[causal_dt].min(axis=1)
        # A strict-inequality nudge so the child starts after, not exactly on,
        # the parent's birth (lognormal hours, capped at ~30 days). Whole
        # seconds only, so the shift never leaks sub-second noise into dates.
        eps_secs = np.minimum(
            self.rng.lognormal(np.log(6 * 3600), 1.1, size=len(df)), 30 * 86400
        ).astype("int64")
        epsilon = pd.to_timedelta(eps_secs, unit="s")
        one_sec = pd.Timedelta(seconds=1)
        total_shift = pd.Series(pd.Timedelta(0), index=df.index)
        strict_shift = pd.Series(pd.Timedelta(0), index=df.index)

        for rel in rels:
            parent_df = self.context.get(rel.parent_table)
            if parent_df is None or rel.child_key not in df.columns:
                continue
            # An ingest timestamp records when a row was *recorded*, not when
            # anything happened, so it must never define a parent's birth. Left
            # in, it drags the parent's earliest date backwards and lets genuine
            # children appear to precede their parent. Same for lifecycle
            # timestamps, which are consequences of the row, not its origin.
            parent_dt = [c for c in _dt_cols(parent_df, parent_df.columns)
                         if c not in self._derived_time_columns(rel.parent_table)]
            if not parent_dt:
                continue
            if not parent_dt:
                continue
            parent_birth = parent_df.set_index(rel.parent_key)[parent_dt].min(axis=1)
            # Duplicate parent keys can occur in self-referential/looped data;
            # keep the first so reindex stays 1-to-1.
            parent_birth = parent_birth[~parent_birth.index.duplicated(keep="first")]
            mapped = parent_birth.reindex(df[rel.child_key].values)
            mapped.index = df.index
            start = _causal_start(df, rel, child_min)
            # A key drawn by temporal eligibility already names a parent alive
            # at the row's moment, so the row keeps its time: only the hard
            # floor below applies, never the comfortable margin.
            if not (rel.parent_time and rel.child_time):
                required = mapped + epsilon                  # earliest allowed child start
                deficit = (required - (start + total_shift))
                deficit = deficit.where(deficit > pd.Timedelta(0), pd.Timedelta(0))
                total_shift = total_shift + deficit.fillna(pd.Timedelta(0))
            # The hard causality floor: one second after the parent's birth.
            strict = (mapped + one_sec) - (start + strict_shift)
            strict = strict.where(strict > pd.Timedelta(0), pd.Timedelta(0))
            strict_shift = strict_shift + strict.fillna(pd.Timedelta(0))

        if (total_shift > pd.Timedelta(0)).any():
            # Whole days, not hours: shifting by the exact deficit plus a few
            # hours parked every moved row in the small hours after its
            # parent's (often midnight) birth, so a fifth of all orders
            # landed between 1am and 5am. A whole-day shift still clears the
            # deficit and keeps each row's own time of day.
            total_shift = total_shift.dt.ceil("D")
            strict_shift = strict_shift.dt.ceil("s")
            # The comfortable shift must not push any column past its declared
            # end: cap each row's shift at the tightest remaining headroom
            # across its shifted columns. When even the hard causality floor
            # exceeds the headroom (parent born at the window's edge),
            # causality wins over the bound, loudly.
            # Soft cap (declared column ends): causality may exceed it, with
            # a warning.
            cap_soft = pd.Series(pd.Timedelta.max, index=df.index)
            for c in child_dt:
                declared_end = col_params.get(c, {}).get("end")
                if declared_end is None:
                    continue
                try:
                    end_ts = pd.Timestamp(declared_end)
                except (TypeError, ValueError):
                    continue
                if end_ts.normalize() == end_ts:
                    end_ts = end_ts + pd.Timedelta(days=1) - one_sec  # within that day
                cap_soft = np.minimum(cap_soft, (end_ts - df[c]).dt.floor("s"))
            # Hard cap (exact-curve period buckets): a shifted row must stay
            # inside its bucket, or value would cross a period boundary and
            # break the declared aggregate. Declared aggregates outrank the
            # causality fix, so this cap is never exceeded.
            from misata.engines.fact_engine import PERIOD_INDEX_COLUMN
            cap_hard = pd.Series(pd.Timedelta.max, index=df.index)
            if PERIOD_INDEX_COLUMN in df.columns:
                for curve in self._get_exact_outcome_curves(table_name):
                    t_col = getattr(curve, "time_column", None)
                    if t_col not in df.columns:
                        continue
                    try:
                        resolved = self.fact_engine._resolve_curve(
                            curve, self.config.get_columns(table_name))
                        bucket_ends = pd.Series(
                            [b.end for b in resolved.buckets])
                        row_end = bucket_ends.reindex(
                            df[PERIOD_INDEX_COLUMN].values).values
                        row_end = pd.Series(pd.to_datetime(row_end),
                                            index=df.index)
                        cap_hard = np.minimum(
                            cap_hard,
                            (row_end - one_sec - df[t_col]).dt.floor("s"))
                    except Exception:  # noqa: BLE001 - a curve whose buckets cannot be resolved adds no hard cap
                        continue
            cap = np.minimum(cap_soft, cap_hard)
            capped = np.minimum(total_shift, cap.where(cap > pd.Timedelta(0), pd.Timedelta(0)))
            final_shift = np.maximum(capped, strict_shift)
            # Declared aggregates win over causality: never cross a bucket.
            cap_hard_nonneg = cap_hard.where(cap_hard > pd.Timedelta(0), pd.Timedelta(0))
            unresolved = int((final_shift > cap_hard_nonneg).sum())
            final_shift = np.minimum(final_shift, cap_hard_nonneg)
            soft_overruns = int((final_shift > cap_soft).sum())
            if soft_overruns:
                warn(
                    f"Table '{table_name}': {soft_overruns} row(s) must "
                    f"postdate a parent born at the edge of the declared date "
                    f"range; causality takes precedence over the declared max "
                    f"date. Widen the child's date range to avoid this.",
                    ConformanceWarning,
                )
            if unresolved:
                warn(
                    f"Table '{table_name}': {unresolved} row(s) cannot both "
                    f"postdate their parent and stay inside their declared "
                    f"aggregate period; the declared aggregate takes "
                    f"precedence and these rows keep their period with "
                    f"causality unresolved. The story audit will report "
                    f"them. Align the parent's date range with the curve "
                    f"window to avoid this.",
                    ConformanceWarning,
                )
            self._shift_times(df, table_name, child_dt, final_shift, cap_hard_nonneg)
        return df

    def _shift_times(self, df: pd.DataFrame, table_name: str, columns: list[str],
                     shift: pd.Series, cap: pd.Series) -> None:
        """Move ``columns`` of ``df``, and the times that follow them, by each row's ``shift``.

        A ``date`` is a calendar day, so a shift of a few hours must not hand
        it a time of day: one counted from a moved base moves by the calendar
        days its base's day moved, keeping its declared gap in days; any other
        rounds forward to the next day (still after the parent), or back to
        the same day where rounding forward would cross a curve bucket
        (``cap`` is each row's room before its bucket ends).
        """
        params = {c.name: c.distribution_params or {}
                  for c in self.config.columns.get(table_name, [])}
        types = {c.name: c.type for c in self.config.columns.get(table_name, [])}
        before: dict[str, pd.Series] = {}
        for c in columns + gap_followers(self.config, table_name, df, columns):
            before[c] = df[c]
            shifted = df[c] + shift
            base = params.get(c, {}).get("after_column")
            if types.get(c) == "date" and base in before:
                shifted = df[c] + (pd.to_datetime(df[base]).dt.floor("D")
                                   - pd.to_datetime(before[base]).dt.floor("D"))
            elif types.get(c) == "date":
                ceiled = shifted.dt.ceil("D")
                over = (shift + (ceiled - shifted)) > cap
                shifted = ceiled.where(~over, shifted.dt.floor("D"))
            df[c] = self._moved_follower_by_latest(df, table_name, c, shifted,
                                                   types.get(c) == "date")

    def _moved_follower_by_latest(self, df: pd.DataFrame, table_name: str, column: str,
                                  moved: pd.Series, date_only: bool) -> pd.Series:
        """``moved`` kept no later than ``column``'s declared ``latest``.

        A time declared ``after_column`` moves with its base to keep its gap;
        a move that carries it past ``latest`` lands it before ``latest``
        instead, as its generation would have (see :meth:`_no_later_than`).
        """
        params = next((c.distribution_params or {} for c in self.config.get_columns(table_name)
                       if c.name == column), {})
        base_col = str(params.get("after_column") or "")
        if params.get("latest") is None or base_col not in df.columns:
            return moved
        base = pd.DatetimeIndex(pd.to_datetime(df[base_col], errors="coerce"))
        if date_only:
            base = base.normalize()
        earliest = base + pd.Timedelta(days=params.get("min_delta_days", 1))
        bounded = self._no_later_than(pd.DatetimeIndex(moved), earliest, base, params["latest"],
                                      date_only=date_only, where=f"{table_name}.{column}",
                                      parent=base_col)
        return pd.Series(bounded, index=moved.index)

    def _fix_denormalized_parent_columns(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """A denormalized copy of a parent attribute must equal the parent's.

        When a child table carries a column that ALSO exists on an FK parent
        AND the column name carries the parent's head noun (transactions.
        merchant_city ↔ merchants.merchant_city), the child value is the
        parent's value for that row. Generated independently, they would
        disagree on almost every row and the first JOIN would expose it.
        The head-noun requirement keeps generic names (status, created_at)
        from being overwritten wrongly. Columns with their own declared
        derivation (depends_on, formula, rollup) are left alone.
        """
        rels = [r for r in self.config.relationships if r.child_table == table_name]
        if not rels:
            return df
        col_params = {
            c.name: (c.distribution_params or {})
            for c in self.config.columns.get(table_name, [])
        }
        for rel in rels:
            parent_df = self.context.get(rel.parent_table)
            if parent_df is None or rel.child_key not in df.columns:
                continue
            head = rel.parent_table.lower().rstrip("s")
            shared = [
                c for c in df.columns
                if c in parent_df.columns
                and c != rel.child_key
                and not c.lower().endswith("_id")
                and (
                    c.lower().startswith(head + "_")
                    # A parent-owned attribute shared by exact name is the
                    # parent's value: an order_item's unit_price is the
                    # product's price, not an independent draw. Restricted to
                    # intrinsic attributes so generic columns (status, name,
                    # created_at) are never blindly copied across a join.
                    or c.lower() in _PARENT_OWNED_ATTRS
                )
                and not any(k in col_params.get(c, {}) for k in ("depends_on", "formula", "rollup"))
            ]
            if not shared:
                continue
            parent_idx = parent_df.set_index(rel.parent_key)
            for c in shared:
                mapped = df[rel.child_key].map(parent_idx[c])
                declared = col_params.get(c, {}).get("choices")
                if declared:
                    # The child declares its own vocabulary for this column.
                    # If the parent's values fall outside it, this is NOT a
                    # denormalized copy (a support ticket's category is not
                    # the product's category); the declaration wins.
                    allowed = {str(v) for v in declared}
                    seen = {str(v) for v in mapped.dropna().unique()}
                    if not seen.issubset(allowed):
                        continue
                df[c] = mapped.where(mapped.notna(), df[c])
        return df

    _AMOUNT_COLS = ("amount", "total", "total_amount", "order_total", "subtotal",
                    "line_total", "total_price")
    _QTY_COLS = ("quantity", "qty", "units")

    def _fix_amount_from_parent_price(self, df: pd.DataFrame, table_name: str,
                                      protected: set) -> pd.DataFrame:
        """An order line's amount is its product's price times its quantity.

        Drawn independently, an amount rarely equals ``price * quantity`` and
        is often below a single unit's price, which the first JOIN to products
        exposes. When a row has a quantity and references
        a parent with a price, the amount is derived. Columns that carry a
        declared outcome (curve, rollup, formula, dependency) or are otherwise
        protected keep their values: the declaration wins.
        """
        qty = next((c for c in self._QTY_COLS if c in df.columns), None)
        amt = next((c for c in self._AMOUNT_COLS if c in df.columns), None)
        if qty is None or amt is None or amt in protected:
            return df
        params = next((c.distribution_params or {} for c in self.config.columns.get(table_name, [])
                       if c.name == amt), {})
        if any(k in params for k in ("formula", "rollup", "depends_on", "after_column")):
            return df
        for curve in list(getattr(self.config, "outcome_curves", None) or []):
            if getattr(curve, "table", None) == table_name and \
                    getattr(curve, "column", None) == amt:
                return df
        for rel in self.config.relationships:
            if rel.child_table != table_name or rel.child_key not in df.columns:
                continue
            parent_df = self.context.get(rel.parent_table)
            if parent_df is None or rel.parent_key not in parent_df.columns:
                continue
            price_col = next((c for c in ("price", "unit_price", "list_price")
                              if c in parent_df.columns), None)
            if price_col is None:
                continue
            prices = df[rel.child_key].map(
                parent_df.drop_duplicates(rel.parent_key).set_index(rel.parent_key)[price_col])
            q = pd.to_numeric(df[qty], errors="coerce")
            derived = (pd.to_numeric(prices, errors="coerce") * q).round(2)
            ok = derived.notna()
            if ok.any():
                df.loc[ok, amt] = derived[ok]
            break
        return df

    def _apply_state_machine(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """Assign entity states via a Markov transition model.

        Table-level spec (via ``Table.state_machine`` or ``__state_machine__``
        in the dict schema, passed through as ``_state_machine`` in
        distribution_params of a sentinel column):

            __state_machine__:
              state_column: patient_status
              initial_state: enrolled
              transitions:
                enrolled:
                  on_treatment: 0.97
                  screen_failure: 0.03
                on_treatment:
                  completed: 0.77
                  dropout: 0.23

        The state machine assigns one terminal state to every row based on
        the declared transition probabilities. Chained transitions are
        followed until a terminal state (no outgoing transitions) is reached
        or the chain exceeds 20 hops.
        """
        table_obj = self.config.get_table(table_name)
        sm_spec = getattr(table_obj, "state_machine", None) or {}
        if not sm_spec:
            return df

        if isinstance(sm_spec, dict):
            state_col = sm_spec.get("state_column")
            initial = sm_spec.get("initial_state")
            transitions = sm_spec.get("transitions", {})
        else:
            return df

        if not state_col or not initial or not transitions:
            return df

        def _traverse(start: str) -> str:
            state = start
            for _ in range(20):
                nexts = transitions.get(state, {})
                if not nexts:
                    return state
                states = list(nexts.keys())
                probs = np.array([float(nexts[s]) for s in states], dtype=float)
                probs /= probs.sum()
                state = str(self.rng.choice(states, p=probs))
            return state

        states = [str(_traverse(initial)) for _ in range(len(df))]

        # LLMs regularly point a state machine at the FK column (state_column:
        # "status_id") while the transitions speak in LABELS. Writing labels
        # into an FK breaks referential integrity, so translate label → parent
        # id via the statuses lookup table.
        rel = next(
            (r for r in self.config.relationships
             if r.child_table == table_name and r.child_key == state_col),
            None,
        )
        if rel is not None and rel.parent_table in self.context:
            parent_df = self.context[rel.parent_table]
            label_col = next(
                (c for c in parent_df.columns if c != rel.parent_key
                 and (pd.api.types.is_object_dtype(parent_df[c])
                      or pd.api.types.is_string_dtype(parent_df[c]))),
                None,
            )
            if label_col is not None:
                label_to_id = {
                    str(lbl).strip().lower(): pid
                    for pid, lbl in zip(parent_df[rel.parent_key], parent_df[label_col], strict=True)
                }
                hits = sum(1 for s in states if s.strip().lower() in label_to_id)
                if hits >= len(states) * 0.5:
                    _fallback = next(iter(label_to_id.values()))
                    unmatched = {s for s in states if s.strip().lower() not in label_to_id}
                    if unmatched:
                        warn(
                            f"state_machine on {table_name}.{state_col}: states "
                            f"{sorted(unmatched)} missing from {rel.parent_table}; "
                            f"mapped to an existing id.",
                            ConformanceWarning,
                        )
                    states = [label_to_id.get(s.strip().lower(), _fallback) for s in states]

        df[state_col] = states
        return df

    def _apply_null_if(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """Set column to NaN/NaT where a sibling column matches a trigger value.

        Reads ``null_if`` from each column's distribution_params:
            null_if: {"column": "status", "values": ["cancelled", "refunded"]}
        or the shorthand single-value form:
            null_if: {"column": "status", "value": "cancelled"}
        """
        for col in self.config.columns.get(table_name, []):
            self._null_where_declared(df, col)
        return df

    @staticmethod
    def _null_where_declared(df: pd.DataFrame, col: Column) -> None:
        """Blank ``col`` on the rows its ``null_if`` names, in place."""
        spec = col.distribution_params.get("null_if")
        if not spec:
            return
        ref_col = spec.get("column")
        trigger_values = spec.get("values") or ([spec["value"]] if "value" in spec else [])
        if not ref_col or not trigger_values or ref_col not in df.columns or col.name not in df.columns:
            return
        _null_column(df, col.name, df[ref_col].isin(trigger_values))

    def _apply_formula_columns(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """Apply formula-based derived columns using context for lookups."""
        try:
            from misata.formulas import FormulaEngine
        except ImportError:
            return df

        columns = self.config.get_columns(table_name)
        formula_cols = [c for c in columns if c.distribution_params.get("formula")]

        if not formula_cols:
            return df

        # FormulaEngine now needs context, not full data
        # BUT FormulaEngine expects full DataFrames in tables dict for lookups
        # Our self.context IS a Dict[str, pd.DataFrame], just restricted columns
        # So it should work if the formulas only ref columns in context (like id, price)
        # Note: We need to make sure context has columns needed for formulas!
        # Current _update_context only saves PK/FKs.
        # TODO: Analyze formulas to find required context columns?
        # For now, simplistic approach: formulas usually look up 'price', 'cost' etc.
        # We might need to store more in context.
        # Let's trust user or update _update_context to be smarter later.

        # Merge context with the live local df so same-table column references
        # in formulas (e.g. profit = revenue - cost) resolve correctly.
        tables_for_engine = {**self.context, table_name: df}
        engine = FormulaEngine(tables_for_engine)

        # Authoritative FK mapping from the declared relationships: parent table →
        # the exact child FK column. This lets a cross-table formula
        # (@employees.hourly_rate) join on the real FK instead of guessing from
        # column names, which mis-joins when the parent PK is "id" and the child
        # FK is "employee_id".
        fk_mappings = {
            rel.parent_table: rel.child_key
            for rel in self.config.relationships
            if rel.child_table == table_name
        }

        for col in formula_cols:
            formula = col.distribution_params["formula"]
            try:
                result = engine.evaluate_with_lookups(df, formula, fk_mappings=fk_mappings)
                df[col.name] = result
                # A derived value is still blank where the row says it has none.
                self._null_where_declared(df, col)
            except (ValueError, ImportError) as e:
                warn(f"Formula column '{col.name}' skipped: {e}", ConformanceWarning)

        return df

    def _fix_correlated_columns(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """Post-process to fix common semantically correlated columns."""
        table = self.config.get_table(table_name)
        protected_columns = self._get_protected_generation_columns(table_name, table) if table else set()

        # Runs here (the choke point every generation path passes through)
        # so denormalized parent copies agree regardless of code path.
        df = self._fix_denormalized_parent_columns(df, table_name)
        df = self._fix_amount_from_parent_price(df, table_name, protected_columns)

        df = apply_realism_rules(df, table_name, rng=self.rng, protected=protected_columns,
                                 declared=self._declared_value_columns(table_name))

        realism = self._get_realism_config()
        if realism and realism.coherence != "off":
            df = self.coherence_engine.apply(
                df,
                table_name,
                mode=realism.coherence,
                protected_columns=protected_columns,
            )

        workflow_name = self._workflow_for_table(table) if table else None
        if workflow_name:
            df = self.workflow_engine.apply_workflow(
                df,
                workflow_name,
                protected_columns=protected_columns,
            )

        # Last word on uniqueness, after every pass has had its turn.
        # `_fix_email_from_name` derives the address from the person's name,
        # which is right (a mismatched name and email is the loudest tell that
        # data is fake) and which reintroduces duplicates the generator had
        # already resolved: two rows drawn from the same name pool produce the
        # same address. generate_column alone cannot hold it, because a later
        # pass rewrites the column.
        for column in self.config.columns.get(table_name, []):
            if column.unique and column.name in df.columns:
                df[column.name] = self._enforce_unique_text(
                    table_name, column, df[column.name].to_numpy())

        return df

    def _rollup_specs(self) -> list:
        """Declared and inferred roll-ups, minus those onto a column another declaration owns.

        Roll-ups run after generation, so an *inferred* roll-up could overwrite
        a declared outcome curve (in the canonical orders/order_items schema,
        order_total would become the sum of its line items and the declared
        monthly revenue would stop adding up), a ledger's posted amounts or a
        first child's pinned values. The declaration wins; the roll-up on that
        column is dropped with a warning.
        """
        from misata.rollups import collect_declared_rollups, governed_columns, infer_rollups

        rollup_specs = collect_declared_rollups(self.config)
        try:
            rollup_specs = rollup_specs + infer_rollups(self.config)
        except Exception:  # noqa: BLE001 - inference is best-effort and never blocks generation
            pass

        governed = governed_columns(self.config)
        if not (governed and rollup_specs):
            return rollup_specs
        kept = []
        for spec in rollup_specs:
            owner = governed.get((spec.parent_table, spec.target_column))
            if owner:
                warn(
                    f"{spec.parent_table}.{spec.target_column} is governed by {owner}, "
                    f"so the roll-up from {spec.from_table} was not applied to it (the "
                    f"declared aggregate takes precedence). To have both hold, let the "
                    f"roll-up write a different column.",
                    ConformanceWarning,
                )
                continue
            kept.append(spec)
        return kept

    def _plan_buffers(self, sorted_tables: List[str], cascade_events: list,
                      bounded_memory: bool) -> "_BufferPlan":
        """Decide which tables a post-generation pass needs whole.

        Every pass that rewrites a table from all of its rows (cascades,
        roll-ups, identities, lifecycles, structure and dynamics passes,
        composite keys) needs that table materialised; everything else streams.
        """
        from misata.bitemporal import bitemporal_tables
        from misata.crosstable import collect_cross_table_constraints
        from misata.dynamics import dynamics_tables
        from misata.eventlog import event_log_tables
        from misata.graphs import graph_tables
        from misata.rollups import RollupAccumulator, is_streamable
        from misata.windowlabels import window_label_tables

        config = self.config
        present = set(sorted_tables)

        # Cross-table roll-ups compute parent summary columns from child facts
        # so the data reconciles under a JOIN; parent and child buffer together.
        # Under bounded memory a one-hop roll-up is built from per-batch
        # partials while its child streams, so only the parent is held.
        rollup_specs = self._rollup_specs()
        stream_specs = [s for s in rollup_specs if bounded_memory and is_streamable(s)]
        rollup_acc = RollupAccumulator(stream_specs) if stream_specs else None
        rollup_specs = [s for s in rollup_specs if s not in stream_specs]
        rollup_tables: set = {s.parent_table for s in stream_specs}
        for s in rollup_specs:
            rollup_tables.add(s.parent_table)
            rollup_tables.add(s.from_table)
            # A multi-hop roll-up needs every intermediate table materialised
            # to walk the fk chain (payments -> orders -> customers).
            for hop in (s.via or []):
                rollup_tables.add(hop)

        # Retention rewrites entity keys and event timestamps; missingness and
        # late arrival rewrite whole columns. An event log rewrites the child
        # table from its entities' states; graph and bitemporal passes rewrite
        # whole tables from a structure; joint satisfaction rewrites whole
        # columns from a solved cell table; a degraded table carries the
        # declarations written against it (missingness, outliers, typos, time
        # grids); a process reads its whole cases table. All need every row.
        dyn_tables = dynamics_tables(config)
        dyn_tables |= {t for t in event_log_tables(config) if t in present}
        dyn_tables |= {t for t in graph_tables(config) if t in present}
        dyn_tables |= {t for t in bitemporal_tables(config) if t in present}
        dyn_tables |= {spec.table
                       for spec in (getattr(config, "joint_distributions", None) or [])
                       if spec.table in present}
        dyn_tables |= {s.table for s in (getattr(config, "degradations", None) or [])
                       if s.table in present}
        # Interval guarantees rewrite timelines, resources and child moments
        # over whole tables, reading parents and children together.
        from misata.intervals import interval_tables
        dyn_tables |= {t for t in interval_tables(config) if t in present}

        # A lifecycle rewrites its table's state column and per-state
        # timestamps over the whole table, so that table buffers.
        lifecycle_tables = {
            s.table for s in (getattr(config, "lifecycles", None) or [])
            if s.table in present
        }
        dyn_tables |= {p.cases_table for p in (getattr(config, "processes", None) or [])
                       if p.cases_table in present}

        # Cross-table clamps (refund <= its order's total; payments per order
        # never exceed the order) need both sides materialised too.
        xt_constraints = collect_cross_table_constraints(config)
        for child_name, c in xt_constraints:
            rollup_tables.add(child_name)
            if getattr(c, "parent_table", None):
                rollup_tables.add(c.parent_table)

        # Group shares, waterfalls, stock flows and SCD2 histories rewrite
        # their columns over the whole table at once.
        group_share_specs = [s for s in (getattr(config, "group_shares", None) or [])
                             if s.table in present]
        waterfall_specs = [s for s in (getattr(config, "waterfalls", None) or [])
                           if s.table in present]
        stock_flow_specs = [s for s in (getattr(config, "stock_flows", None) or [])
                            if s.table in present]
        # A posted ledger reads its sources and entity whole and writes its
        # ledger and fee tables outright, so those are built by the pass
        # rather than generated.
        from misata.stockflow import posted_tables, sourced_tables
        stock_flow_tables = {t for s in stock_flow_specs for t in sourced_tables(s)} & present
        posted = {t for s in stock_flow_specs for t in posted_tables(s)} & present
        scd2_tables = {
            t.name for t in config.tables
            if getattr(t, "scd2", None) is not None and t.name in present
        }

        cascade_tables: set = set()
        for event in cascade_events:
            cascade_tables.add(event.table)
            cascade_tables.update(event.propagate_to.keys())
        # A composite key, a column-to-column rule or a balanced ledger has to
        # hold across the whole table, not one batch at a time, so those
        # tables are buffered.
        whole_table_rules = {
            t.name for t in config.tables
            if any(c.type in ("unique_combination", "inequality", "balanced_ledger")
                   for c in (t.constraints or []))
        }
        # A window label reads every event of an entity, wherever it falls in
        # generation, so its table and its events' table are held whole.
        tables = (window_label_tables(config, present) | cascade_tables | rollup_tables
                  | {s.table for s in group_share_specs}
                  | {s.table for s in waterfall_specs}
                  | scd2_tables
                  | {s.table for s in stock_flow_specs} | stock_flow_tables
                  | lifecycle_tables | dyn_tables | whole_table_rules)
        return _BufferPlan(
            tables=tables, whole_table_rules=whole_table_rules,
            lifecycle_tables=lifecycle_tables, dyn_tables=dyn_tables,
            rollup_specs=rollup_specs, rollup_acc=rollup_acc,
            xt_constraints=xt_constraints, group_share_specs=group_share_specs,
            waterfall_specs=waterfall_specs, stock_flow_specs=stock_flow_specs,
            scd2_tables=scd2_tables, posted_tables=posted,
        )

    def _degraded_table(self, table_name: str, trajectory: pd.DataFrame) -> pd.DataFrame:
        """A degradation trajectory with the table's other declared columns.

        The trajectory owns the rows; any other columns the table declares are
        generated onto it, so ``quality`` and ``control_type`` still come from
        the schema.
        """
        traj = trajectory.reset_index(drop=True)
        extra_cols = [c for c in self.config.columns.get(table_name, [])
                      if c.name not in traj.columns]
        for col in extra_cols:
            traj[col.name] = self.generate_column(table_name, col, len(traj), traj)
        return traj

    def _buffer_table(self, table_name: str, plan: "_BufferPlan") -> Optional[pd.DataFrame]:
        """Generate a table whole and apply the passes that must precede its children."""
        batches = list(self.generate_batches(table_name))
        if not batches:
            return None
        df = pd.concat(batches, ignore_index=True)
        if table_name in plan.whole_table_rules:
            df = self._whole_table_rules(table_name, df)
            self._refresh_context(table_name, df)
        # Lifecycles run before the children are generated: rewriting the
        # state column changes which parents a filtered relationship considers
        # eligible (shipments only attach to shipped orders), so children must
        # see the final states through the refreshed context.
        if plan.lifecycle_tables and table_name in plan.lifecycle_tables:
            from misata.lifecycle import apply_lifecycles, lifecycles_for_table
            for spec in lifecycles_for_table(self.config, table_name):
                with self._anchor("identity", "lifecycle", table_name, spec.state_column):
                    apply_lifecycles(
                        {table_name: df},
                        type("_One", (), {"lifecycles": [spec]})(),
                        self.rng,
                        date_columns=[c.name for c in self.config.get_columns(table_name)
                                      if c.type == "date"],
                        durations={spec.name: self._lifecycle_durations(table_name, spec, df)},
                    )
            self._refresh_context(table_name, df)
        return df

    def _lifecycle_durations(self, table_name: str, spec: Any,
                             df: pd.DataFrame) -> dict[str, np.ndarray]:
        """How long each row stays in each state that declares a ``duration``, in nanoseconds.

        A duration is drawn as a float column with the state's parameters,
        so its distribution, bounds and ``profiles`` on the row's own
        columns (a stay by encounter type) mean what they mean on a column.
        The column carries a neutral name and no quantization, so no prior
        or value grid keyed on column and table names reshapes the draw.
        """
        from misata.lifecycle import duration_ns

        out: dict[str, np.ndarray] = {}
        for state in spec.states:
            if not state.duration:
                continue
            params = {k: v for k, v in state.duration.items() if k != "unit"}
            column = Column(name="lifecycle_gap", type="float",
                            distribution_params={**params, "quantize": False})
            values = self.generate_column(table_name, column, len(df), df)
            out[state.name] = duration_ns(values, state.duration.get("unit", "days"))
        return out

    def _apply_table_identities(self, buffered: Dict[str, pd.DataFrame],
                                plan: "_BufferPlan") -> None:
        """Group shares, waterfalls, posted containment, stock flows and SCD2 histories, in order.

        Each is applied per table; one that cannot be applied warns and
        leaves its table as generated.
        """
        if plan.group_share_specs:
            from misata.shares import apply_group_shares
            for spec in plan.group_share_specs:
                if spec.table in buffered:
                    try:
                        with self._anchor("identity", "group_shares",
                                          spec.table, spec.measure):
                            buffered[spec.table] = apply_group_shares(
                                buffered[spec.table], spec, self.config, self.rng
                            )
                    except Exception:  # noqa: BLE001 - a failed pass warns and leaves the table as generated
                        warn(
                            f"group_shares on {spec.table}.{spec.measure} "
                            "could not be applied; leaving the table as generated",
                            ConformanceWarning,
                        )
        if plan.waterfall_specs:
            from misata.waterfall import apply_waterfalls
            by_table: Dict[str, list] = {}
            for spec in plan.waterfall_specs:
                by_table.setdefault(spec.table, []).append(spec)
            for w_table, table_specs in by_table.items():
                if w_table in buffered:
                    try:
                        with self._anchor("identity", "waterfall", w_table):
                            buffered[w_table] = apply_waterfalls(
                                buffered[w_table], table_specs, self.rng
                            )
                    except Exception:  # noqa: BLE001 - a failed pass warns and leaves the table as generated
                        warn(
                            f"waterfall on {w_table} could not be applied; "
                            "leaving the table as generated",
                            ConformanceWarning,
                        )
        if plan.stock_flow_specs:
            self._apply_stock_flows(buffered, plan.stock_flow_specs)
        if plan.scd2_tables:
            from misata.scd2 import apply_scd2
            for t_name in plan.scd2_tables:
                table_cfg = self.config.get_table(t_name)
                if t_name in buffered and table_cfg is not None and table_cfg.scd2 is not None:
                    scd2 = table_cfg.scd2
                    try:
                        vf_params = next(
                            (c.distribution_params for c in
                             self.config.get_columns(t_name)
                             if c.name == scd2.valid_from), {})
                        with self._anchor("identity", "scd2", t_name):
                            buffered[t_name] = apply_scd2(
                                buffered[t_name], scd2, self.rng,
                                col_params=vf_params, table_name=t_name)
                    except Exception:  # noqa: BLE001 - a failed pass warns and leaves the table as generated
                        warn(
                            f"scd2 on {t_name} could not be applied; "
                            "leaving the table as generated",
                            ConformanceWarning,)

    def _apply_stock_flows(self, buffered: dict[str, pd.DataFrame],
                           specs: list[StockFlowIdentity]) -> None:
        """Post each stock flow: sourced ledgers from their sources, others in place.

        An in-place stock flow that cannot be applied warns and leaves its
        table as generated.
        """
        from misata.intervals import apply_containment, posted_contained_relationships
        from misata.stockflow import apply_stock_flow
        if posted_contained_relationships(self.config):
            # A posted ledger reads its sources' times, so a contained
            # moment is settled before the ledger is posted from it.
            with self._anchor("identity", "posted_containment"):
                apply_containment(buffered, self.config, self.rng, posted=True)
        for spec in specs:
            if spec.sourced:
                self._post_stock_flow(buffered, spec)
            elif spec.table in buffered:
                try:
                    with self._anchor("identity", "stock_flow", spec.table):
                        buffered[spec.table] = apply_stock_flow(
                            buffered[spec.table], spec, self.rng)
                except Exception:  # noqa: BLE001 - a failed pass warns and leaves the table as generated
                    warn(
                        f"stock_flow on {spec.table} could not be applied; "
                        "leaving the table as generated",
                        ConformanceWarning,)

    def _post_stock_flow(self, buffered: dict[str, pd.DataFrame],
                         spec: StockFlowIdentity) -> None:
        """Post a sourced ledger: its fees, then its rows, then each entity's balance.

        Runs once every source is complete, so the fees and the ledger are
        the same whatever the batch size. A ledger the target already holds
        is left alone; one whose sources or entity the target holds is
        refused, since those rows are not in this run.
        """
        from misata.stockflow import (derive_stock_flow, post_fees, sourced_tables,
                                      write_entity_balance)

        if spec.table in self._skip_tables:
            return
        preloaded = sorted(t for t in sourced_tables(spec) if t in self._skip_tables)
        if preloaded:
            raise MisataError(f"the stock flow on {spec.table} posts from "
                              f"{', '.join(preloaded)}, which the target already holds and "
                              f"this run does not generate; generate those tables in this "
                              f"run to post from them")
        declared = {t: {c.name: c for c in self.config.get_columns(t)}
                    for t in sourced_tables(spec)}
        entity_name = spec.entity.table if spec.entity is not None else None
        with self._anchor("identity", "stock_flow", spec.table):
            if spec.fee is not None:
                fees = post_fees(spec, buffered, buffered.get(entity_name or ""),
                                 declared=declared)
                buffered[spec.fee.table] = self._fee_table(spec.fee, spec.fee_source, fees)
                self._refresh_context(spec.fee.table, buffered[spec.fee.table])
            ledger = derive_stock_flow(spec, buffered, buffered.get(entity_name or ""),
                                       declared=declared)
            buffered[spec.table] = ledger
            if entity_name in buffered:
                buffered[entity_name] = write_entity_balance(buffered[entity_name], ledger, spec)
                self._refresh_context(entity_name, buffered[entity_name])

    def _fee_table(self, fee: StockFlowFee, posting: Any, fees: pd.DataFrame) -> pd.DataFrame:
        """The fee table: one generated row per fee, carrying the fee's posting.

        Its other declared columns (an id, a fee type) are generated as for
        any table of that many rows; the entity, time, amount and reference
        columns are the fee's own.
        """
        self._row_count_overrides[fee.table] = len(fees)
        try:
            batches = list(self.generate_batches(fee.table))
        finally:
            del self._row_count_overrides[fee.table]
        frame = (pd.concat(batches, ignore_index=True) if batches
                 else pd.DataFrame(index=range(len(fees))))
        frame = frame.reset_index(drop=True)
        for column, values in ((posting.key, fees["key"]), (posting.time_column, fees["time"]),
                               (posting.amount_column, fees["amount"]),
                               (fee.reference_column, fees["reference"])):
            frame[column] = values.to_numpy()
        return frame

    def _apply_rollups_and_clamps(self, buffered: Dict[str, pd.DataFrame],
                                  plan: "_BufferPlan") -> None:
        """Roll-ups and cross-table clamps, interleaved in dependency order.

        1. roll-ups that produce a column some clamp reads (orders.total_amount
           from line items) run first,
        2. then the clamps (payments rescaled to never exceed that total),
        3. then the remaining roll-ups, so an aggregate of clamped values
           (customers.lifetime_value from payments) sums the final numbers.

        A roll-up failure leaves the tables as generated rather than failing
        an otherwise valid run.
        """
        from misata.rollups import apply_rollups

        rollup_acc = plan.rollup_acc
        if rollup_acc is not None:
            try:
                # A child buffered for another reason never streamed past the
                # accumulator; it is complete now, so it is fed in whole.
                for child in rollup_acc.tables():
                    if child in buffered:
                        rollup_acc.update(child, buffered[child])
                rollup_acc.apply(buffered)
            except Exception:  # noqa: BLE001 - a roll-up failure never fails an otherwise valid run
                pass
        rollup_specs, xt_constraints = plan.rollup_specs, plan.xt_constraints
        if not (rollup_specs or xt_constraints):
            return
        try:
            if xt_constraints:
                from misata.crosstable import apply_cross_table_constraints
                clamp_parents = {c.parent_table for _, c in xt_constraints}
                first = [s for s in rollup_specs if s.parent_table in clamp_parents]
                rest = [s for s in rollup_specs if s.parent_table not in clamp_parents]
                apply_rollups(buffered, first, self.config.relationships)
                apply_cross_table_constraints(buffered, xt_constraints, self.config)
                apply_rollups(buffered, rest, self.config.relationships)
            else:
                apply_rollups(buffered, rollup_specs, self.config.relationships)
        except Exception:  # noqa: BLE001 - a roll-up failure never fails an otherwise valid run
            pass

    def _apply_structure_passes(self, buffered: Dict[str, pd.DataFrame],
                                dyn_tables: set) -> List[str]:
        """Graphs, joint distributions, bitemporal histories, event logs,
        processes and dynamics, in that order.

        Structure passes rewrite whole tables and come first; the later passes
        only adjust clocks and values on rows that already exist. Dynamics run
        last: retention reassigns event ownership, and missingness has to be
        the final word on which values are null.

        Returns the tables the process pass created, in creation order.
        """
        config = self.config
        # Motifs and closures are graph structure on their own, without
        # dag_edges, so any of the three runs the graph pass.
        if (getattr(config, "dag_edges", None)
                or getattr(config, "closures", None)
                or getattr(config, "graph_motifs", None)):
            from misata.graphs import apply_graphs
            with self._anchor("identity", "graphs"):
                apply_graphs(buffered, config, self.rng)

        if getattr(config, "joint_distributions", None):
            from misata.joint import apply_joint_distributions
            with self._anchor("identity", "joint"):
                apply_joint_distributions(buffered, config, self.rng)

        if getattr(config, "bitemporal", None):
            from misata.bitemporal import apply_bitemporals
            with self._anchor("identity", "bitemporal"):
                apply_bitemporals(buffered, config, self.rng)

        # Event logs rewrite event types and times from the entity's
        # lifecycle; a grid or a late-arrival pass gets the last word on the
        # clock.
        if getattr(config, "event_logs", None):
            from misata.eventlog import apply_event_logs
            with self._anchor("identity", "event_logs"):
                apply_event_logs(buffered, config, self.rng)

        # Processes simulate event logs from the finished cases, before the
        # dynamics pass so missingness or time grids can still apply to them.
        process_tables: List[str] = []
        if getattr(config, "processes", None):
            from misata.process import apply_processes
            with self._anchor("identity", "processes"):
                process_tables = apply_processes(buffered, config, self.rng)

        if dyn_tables:
            from misata.dynamics import apply_dynamics
            with self._anchor("identity", "dynamics"):
                apply_dynamics(buffered, config, self.rng)
        return process_tables

    def _apply_window_labels(self, buffered: Dict[str, pd.DataFrame]) -> None:
        """Write each declared window label from the final rows of its two tables.

        Every other pass has run, so the timestamps the label reads are the
        ones written out and the label is exact. A label whose events come
        from a table preloaded in the target is refused: those rows are not
        in this run, so the label could not see them.
        """
        specs = getattr(self.config, "window_labels", None) or []
        if not specs:
            return
        preloaded = sorted({s.event.table for s in specs
                            if s.event.table in self._skip_tables and s.table in buffered})
        if preloaded:
            raise MisataError(f"window labels read events from {', '.join(preloaded)}, which "
                              f"the target already holds and this run does not generate; "
                              f"generate those tables in this run to label from them")
        from misata.windowlabels import apply_all_window_labels
        apply_all_window_labels(buffered, self.config)

    @staticmethod
    def _normalise_float_zeros(df: pd.DataFrame) -> pd.DataFrame:
        """``df`` with every negative zero in a float column written as zero.

        ``-0.0`` equals ``0.0`` in every comparison, but prints and exports
        with its sign and splits any grouping of the column by its text.
        Adding ``0.0`` clears the sign and changes no other value: NaN stays
        NaN and every non-float column is left as it is. A frame with no
        negative zero is returned as it is; otherwise a copy is.
        """
        signed = [name for name, column in df.items()
                  if pd.api.types.is_float_dtype(column.dtype) and _has_negative_zero(column)]
        if not signed:
            return df
        out = df.copy(deep=False)
        for name in signed:
            out[name] = out[name] + 0.0
        return out

    def generate_all(self, bounded_memory: bool = False):
        """
        Generate all tables in dependency order, then cascade story events
        through the relational graph.

        Memory strategy
        ---------------
        Only tables that a post-generation pass rewrites whole (cascades,
        roll-ups, identities, lifecycles, dynamics) are buffered in memory.
        All other tables stream directly to the caller one batch at a time,
        keeping memory usage proportional to that work rather than total
        dataset size.

        Yields:
            Tuple[str, pd.DataFrame]: (table_name, batch_df)

        Raises:
            InfeasibleSchema: when ``strict`` and the declarations cannot all
                hold. Every entry point generates through here, so none of them
                can skip the check.
        """
        if self.strict:
            from misata.feasibility import check_feasibility
            check_feasibility(self.config)
        sorted_tables = self.topological_sort()
        cascade_events = [e for e in (self.config.events or []) if e.propagate_to]

        # A degraded table is produced per unit, not per row: its length is the
        # sum of the drawn lives, because a unit that lives 300 cycles has 300
        # readings. Row-at-a-time generation cannot express that, so it is
        # produced whole here and the normal loop skips it. This lives in
        # generate_all, not in one public entry point, because every entry
        # point (the CLI builds a DataSimulator directly) generates through it.
        degraded: Dict[str, pd.DataFrame] = {}
        for spec in (getattr(self.config, "degradations", None) or []):
            from misata.degradation import generate as _degrade
            degraded[spec.table] = _degrade(spec, seed=self.config.seed or 42)

        plan = self._plan_buffers(sorted_tables, cascade_events, bounded_memory)
        rollup_acc = plan.rollup_acc
        buffered: Dict[str, pd.DataFrame] = {}

        # Phase 1: generate in dependency order.
        for table_name in sorted_tables:
            # Append mode: a preloaded table already exists in the target and
            # is not regenerated. Its context (PKs) is already seeded so
            # children can reference its rows.
            if table_name in self._skip_tables or table_name in plan.posted_tables:
                continue
            if table_name in degraded:
                # A declared degradation owns its table outright. It is
                # buffered rather than yielded so the dynamics pass
                # (missingness, outliers, typos, retention, time grids) sees
                # its rows like any other table's.
                buffered[table_name] = self._degraded_table(table_name, degraded[table_name])
            elif table_name in plan.tables:
                df = self._buffer_table(table_name, plan)
                if df is not None:
                    buffered[table_name] = df
            else:
                for batch in self.generate_batches(table_name):
                    if rollup_acc is not None:
                        rollup_acc.update(table_name, batch)
                    yield table_name, self._normalise_float_zeros(batch)

        # Phase 2: cascades, then identities, then roll-ups, over the buffered
        # tables. Group shares run before roll-ups so parent summary columns
        # sum the post-share children.
        for event in cascade_events:
            with self._anchor("cascade", str(event.name), event.table):
                self.propagate_event_cascade(buffered, event)
        self._apply_table_identities(buffered, plan)
        self._apply_rollups_and_clamps(buffered, plan)
        process_tables = self._apply_structure_passes(buffered, plan.dyn_tables)
        self._apply_window_labels(buffered)

        # Phase 3: yield buffered tables in original dependency order.
        for table_name in sorted_tables:
            if table_name in buffered:
                yield table_name, self._normalise_float_zeros(buffered[table_name])
        for table_name in process_tables:
            yield table_name, self._normalise_float_zeros(buffered[table_name])

    def generate_with_reports(
        self,
        *,
        include_tables: bool = False,
        sample_size: int = 5000,
    ) -> GenerationResult:
        """
        Generate all tables and return validation plus optional advisory reports.

        By default, reports are built from bounded reservoir samples so this
        method stays safe for large runs. Pass `include_tables=True` only when
        you explicitly want full in-memory tables returned.
        """
        full_tables: Dict[str, pd.DataFrame] = {}
        sampler = ReservoirTableSampler(sample_size=sample_size, rng=self.rng)
        validator = StreamingDataValidator(self.config)

        for table_name, batch_df in self.generate_all():
            validator.consume(table_name, batch_df)
            sampler.consume(table_name, batch_df)

            if include_tables:
                existing = full_tables.get(table_name)
                full_tables[table_name] = batch_df if existing is None else pd.concat([existing, batch_df], ignore_index=True)

        realism = self._get_realism_config()
        requested_reports = list(realism.reports) if realism else []
        validation_report = validator.finalize()
        sampled_tables = sampler.get_tables()
        report_tables = full_tables if include_tables else sampled_tables
        bundle = build_generation_report_bundle(
            report_tables,
            self.config,
            reports=requested_reports,
            validation_report=validation_report,
            row_counts=dict(sampler.row_counts),
            sampled=not include_tables,
        )
        return GenerationResult(
            tables=report_tables,
            validation_report=bundle.validation,
            reports=bundle.reports,
            tables_are_samples=not include_tables,
            table_row_counts=dict(sampler.row_counts),
        )

    def export_to_csv(self, output_dir: str = ".") -> None:
        """
        Export all generated tables to CSV files, creating files progressively.
        """
        os.makedirs(output_dir, exist_ok=True)

        # Track open file handles or just append?
        # Appending is safer.
        files_created = set()

        for table_name, batch_df in self.generate_all():
            output_path = os.path.join(output_dir, f"{table_name}.csv")
            mode = 'a' if table_name in files_created else 'w'
            header = table_name not in files_created

            batch_df.to_csv(output_path, mode=mode, header=header, index=False)
            files_created.add(table_name)

    def get_summary(self) -> str:
        """
        Get a summary of generated data (from context).
        Only shows context info since full data isn't kept.
        """
        summary_lines = ["Generated Context Summary (Lightweight):", "=" * 50]

        for table_name, df in self.context.items():
            summary_lines.append(f"\n{table_name}: {len(df):,} rows tracked in context")
            summary_lines.append(f"  Context Columns: {list(df.columns)}")
            summary_lines.append(f"  Context Memory: {df.memory_usage(deep=True).sum() / 1024**2:.2f} MB")

        return "\n".join(summary_lines)
