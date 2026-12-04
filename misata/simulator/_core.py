"""
The DataSimulator class: its state, table ordering and the generation pipeline.

What each step of the pipeline does lives in a mixin: column values in
``columns``, foreign keys in ``foreign_keys``, curves and rates in
``curves``, time coherence in ``temporal``, row rules in ``constraints``,
noise and missingness in ``noise``, whole-table passes in ``tables``,
capsule text in ``text`` and scenario events in ``events``. This module
orders the tables, runs each table's batches through those steps and keeps
the context child tables read from their parents.
"""

import os
from collections import defaultdict, deque
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from misata.assets import AssetStore
from misata.curve_inheritance import TemporalDensityMap
from misata.engines import FactEngine

# Use the original generators.py TextGenerator which supports seed
from misata.generators_legacy import TextGenerator
from misata.noise import NoiseInjector
from misata.planning import GenerationPlanner
from misata.realism import EntityCoherenceEngine, RealisticTextGenerator
from misata.reporting import ReservoirTableSampler, build_generation_report_bundle
from misata.schema import SchemaConfig
from misata.simulator._helpers import (
    _PARENT_OWNED_ATTRS,
    GenerationResult,
    _ParentSpans,
    _Pins,
    _rebatch,
    _with_rules_compiled,
    largest_remainder_split,
    round_half_up,
)
from misata.simulator.columns import ColumnsMixin
from misata.simulator.constraints import ConstraintsMixin
from misata.simulator.curves import CurvesMixin
from misata.simulator.events import EventsMixin
from misata.simulator.foreign_keys import ForeignKeysMixin
from misata.simulator.noise import NoiseMixin
from misata.simulator.tables import TablesMixin
from misata.simulator.temporal import TemporalMixin
from misata.simulator.text import TextMixin
from misata.validation import StreamingDataValidator
from misata.vocabulary import SemanticVocabularyGenerator
from misata.workflows import WorkflowEngine


class DataSimulator(ColumnsMixin, ForeignKeysMixin, CurvesMixin, TemporalMixin,
                    ConstraintsMixin, NoiseMixin, TablesMixin, TextMixin, EventsMixin):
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
    # Rows generated together. Fixed, so the rows depend on the schema, the
    # seed and the version but never on the batch size a caller asks for.
    CHUNK_ROWS = 10_000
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
            batch_size: Rows per yielded batch. Rows are generated in chunks
                of :attr:`CHUNK_ROWS` and handed out in batches of this size,
                so it changes how the rows arrive, never which rows they are.
            smart_mode: Enable LLM-powered context-aware value generation
            use_llm: If smart_mode is True, whether to use LLM (vs curated fallbacks)
            custom_generators: Optional dict of ``{table: {column: callable}}`` where
                each callable receives ``(partial_df, context_tables)`` and returns a
                ``pd.Series`` or array of length ``len(partial_df)``.
            strict: Refuse declarations that cannot all hold, raising
                :class:`~misata.feasibility.InfeasibleSchema` before the first
                row is generated. False keeps the warn-and-resolve behaviour.
        """
        from misata.validation import repair_curve_time_columns, validate_schema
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

    def _declared_columns(self, table_name: str) -> dict[str, Any]:
        """``table_name``'s declared columns by name, the types its conditions are read as."""
        return {c.name: c for c in self.config.get_columns(table_name)}

    # ----------------------------------------------------------------- #
    # temporal eligibility
    # ----------------------------------------------------------------- #

    def _feeds_custom_generator(self, table_name: str) -> bool:
        """True when a descendant of this table has a custom generator.

        A custom generator may read any parent row through ``ctx.parent()``
        and any ancestor's rows through ``ctx.tables``, following its keys up
        (a credit's account's customer's salary).
        """
        return any(True for _ in self._descendant_generators(table_name))

    def _custom_generator_reads(self, table_name: str) -> Optional[set]:
        """The ``(table, column)`` pairs the generators below this table read.

        ``None`` when one of them declares no ``reads``, so it may read any
        column of any ancestor.
        """
        reads: set = set()
        for declared in self._descendant_generators(table_name):
            if declared is None:
                return None
            reads |= declared
        return reads

    def _descendant_generators(self, table_name: str) -> Any:
        """What each custom generator on a descendant of this table declares it reads.

        Yields a set of ``(table, column)`` pairs per generator, or ``None``
        for one that declares nothing: a ``custom_generators`` callable, or a
        registered generator without ``reads``.
        """
        from misata.plugins import generator_reads

        seen = {table_name}
        frontier = [table_name]
        while frontier:
            parent = frontier.pop()
            for rel in self.config.relationships:
                child = rel.child_table
                if rel.parent_table != parent or child in seen:
                    continue
                seen.add(child)
                frontier.append(child)
                for _ in self.custom_generators.get(child) or {}:
                    yield None
                for column in self.config.columns.get(child, []):
                    name = (column.distribution_params or {}).get("generator")
                    if name:
                        yield generator_reads(name)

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
        # keep every column, or the columns its generators declare they read.
        if self._feeds_custom_generator(table_name):
            reads = self._custom_generator_reads(table_name)
            if reads is None:
                return list(df.columns)
            needed_cols.update(column for table, column in reads if table == table_name)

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
                if "relative_to" in col.distribution_params:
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

    def _update_context(self, table_name: str, df: pd.DataFrame) -> None:
        """Keep the columns later tables read from this batch.

        Those are the primary key, each column a child references as its
        ``parent_key``, the columns relationship filters match on, and the
        columns ``relative_to`` date constraints anchor to.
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
        Yield batches of generated data for a table, ``batch_size`` rows each.

        The rows are generated in chunks of :attr:`CHUNK_ROWS` and sliced or
        joined into batches of the requested size; the last batch holds the
        remainder. A table generated whole (a fact table, a reference table)
        is sliced the same way, except at the default size, where it arrives
        as one batch.

        Args:
            table_name: Name of the table to generate

        Yields:
            DataFrame batch
        """
        yield from self._batched(self._generate_chunks(table_name))

    def _batched(self, chunks: Any) -> Any:
        """``chunks`` handed out in batches of ``batch_size`` rows."""
        if self.batch_size == self.CHUNK_ROWS:
            return chunks
        return _rebatch(chunks, self.batch_size)

    def _generate_chunks(self, table_name: str) -> Any:
        """Yield a table's rows in chunks of :attr:`CHUNK_ROWS`, the unit every pass runs on."""
        table = self.config.get_table(table_name)
        if table is None:
            raise ValueError(f"Table '{table_name}' not found in schema")

        self._reset_exact_rate_state(table_name)
        for key in [k for k in self._first_child_parents if k[2] == table_name]:
            del self._first_child_parents[key]
        bounded = self.__dict__.get("_max_children_state", {})
        for key in [k for k in bounded if k[2] == table_name]:
            del bounded[key]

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
            batch_size = min(self.CHUNK_ROWS, total_rows - rows_generated)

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
                                      self._apply_formula_columns, df_batch, table_name,
                                      None, None, rows_generated)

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
                                      self._apply_formula_columns, df_batch, table_name,
                                      None, None, rows_generated)
            df_batch = self._check_formula_inequalities(df_batch, table)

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

            # A column the DDL declares as an expression is computed once more
            # from the final values, nulls included, as the database computes it.
            generated = self._generated_columns(table_name)
            if generated:
                df_batch = self._run_pass("generated", table_name, rows_generated,
                                          self._apply_formula_columns, df_batch, table_name,
                                          generated, None, rows_generated)

            # Update context for future batches/tables
            self._update_context(table_name, df_batch)
            output_df = self._run_pass("noise", table_name, rows_generated,
                                       self._apply_configured_noise,
                                       df_batch.copy(), table_name, table, rows_generated)
            yield output_df

            rows_generated += batch_size

        # Propagate the temporal density map transitively to this table, so its
        # children can weight FK sampling by the inherited density.
        self._propagate_density_map(table_name)

    # ------------------------------------------------------------------
    # RateCurve enforcement
    # ------------------------------------------------------------------

    def _batch_plan(self, key: tuple, table_name: str, rate: float) -> Dict[int, int]:
        """Return the table-wide split of ``round_half_up(rate * rows)`` over its batches.

        Chunk sizes follow from the planned row count and :attr:`CHUNK_ROWS`,
        so the split is known before the first chunk is generated. The result
        maps each chunk's starting row offset to the positives that chunk owes.
        """
        plan = self._exact_rate_state.get(key)
        if plan is None:
            table = self.config.get_table(table_name)
            total = self._planned_row_count(table_name, table.row_count if table else 0)
            offsets = list(range(0, total, self.CHUNK_ROWS))
            sizes = [min(self.CHUNK_ROWS, total - start) for start in offsets]
            shares = largest_remainder_split(
                [rate * size for size in sizes], round_half_up(rate * total))
            plan = self._exact_rate_state[key] = dict(zip(offsets, shares, strict=True))
        return plan

    # ------------------------------------------------------------------
    # Relative-curve cross-batch accumulation
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Deep hierarchy temporal density propagation
    # ------------------------------------------------------------------

    def _get_column_params(self, table_name: str, column_name: str) -> Dict[str, Any]:
        """Return distribution params for a column if present."""
        for column in self.config.get_columns(table_name):
            if column.name == column_name:
                return dict(column.distribution_params)
        return {}

    # ------------------------------------------------------------------
    # Feature 5: Hierarchical cluster / ICC effects
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Stratified profiles (#6)
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # null_rate / nullable — applied last so statistical passes see values
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Informative missingness (#3): MAR / conditional null
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Exact incidence control (#4)
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Temporal / AR(1) time series (#1)
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # State machine (#9)
    # ------------------------------------------------------------------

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
        # A table that streams but descends from a held table waits with it,
        # so every table is yielded after the tables it references. Bounded
        # memory streams instead: its callers write files, not foreign keys.
        held = set() if bounded_memory else self._held_descendants(sorted_tables, plan, degraded)
        held_batches: Dict[str, List[pd.DataFrame]] = {}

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
                yield from self._stream_table(table_name, rollup_acc, held, held_batches)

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

        # Phase 3: yield the held tables in dependency order.
        for table_name in sorted_tables:
            if table_name in buffered:
                yield table_name, self._normalise_float_zeros(buffered[table_name])
            for batch in held_batches.pop(table_name, ()):
                yield table_name, batch
        for table_name in process_tables:
            yield table_name, self._normalise_float_zeros(buffered[table_name])

    def _generated_columns(self, table_name: str) -> set:
        """Columns of ``table_name`` declared as a database expression with a formula."""
        return {c.name for c in self.config.get_columns(table_name)
                if c.computed == "generated" and (c.distribution_params or {}).get("formula")}

    def _stream_table(self, table_name: str, rollup_acc: Any, held: set,
                      held_batches: Dict[str, List[pd.DataFrame]]):
        """Yield a streaming table's batches, or keep them in ``held_batches`` when it is held."""
        chunks = self._generate_chunks(table_name)
        if rollup_acc is not None and table_name in rollup_acc.tables():
            chunks = rollup_acc.feed(table_name, chunks)
        batches = (self._normalise_float_zeros(b) for b in self._batched(chunks))
        if table_name in held:
            held_batches[table_name] = list(batches)
            return
        for batch in batches:
            yield table_name, batch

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
