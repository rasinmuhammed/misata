"""
Misata - declarative synthetic data

Declare what must be true, a revenue curve, a fraud rate, a balanced ledger, a
foreign key that never dangles, and Misata generates realistic relational data
that holds all of it exactly, from a sentence, YAML, SQL DDL or your database.
No ML model, no real data required.

Quickstart::

    import misata

    # One-liner: story → DataFrames
    tables = misata.generate("A SaaS company with 5k users and 20% churn")

    # Two-step: inspect the schema first, then generate
    schema = misata.parse("An ecommerce store with 10k orders")
    print(schema.summary())
    tables = misata.generate_from_schema(schema)

    # LLM-powered (requires GROQ_API_KEY or OPENAI_API_KEY)
    from misata import LLMSchemaGenerator
    gen = LLMSchemaGenerator(provider="groq")
    tables = misata.generate_from_schema(gen.generate_from_story("A fintech fraud dataset"))
"""

__version__ = "0.9.8.1"
__author__ = "Muhammed Rasin"

import importlib
import importlib.util
import sys
import types
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple, Union


# ---------------------------------------------------------------------------
# Top-level convenience functions
# ---------------------------------------------------------------------------

def parse(story: str, rows: int = 10_000) -> "SchemaConfig":
    """Parse a plain-English story into a SchemaConfig.

    Uses the rule-based StoryParser — no API key required.

    Args:
        story: Plain-English description of the dataset.
        rows:  Default row count for the primary table.

    Returns:
        SchemaConfig ready for inspection or generation.

    Example::

        schema = misata.parse("A SaaS company with 5k users")
        print(schema.summary())
    """
    from misata.story_parser import StoryParser
    return StoryParser().parse(story, default_rows=rows)


def preview(story: str, rows: int = 10_000) -> "DetectionReport":
    """Inspect what Misata would generate from a story — without generating any rows.

    Returns a :class:`DetectionReport` describing the detected domain, locale,
    scale, near misses, table preview, and warnings. Useful for confirmation
    flows in UIs and notebooks: show the user *what was understood* before
    committing to generation.

    Args:
        story: Plain-English description of the dataset.
        rows:  Default row count (affects the table preview only — no rows are
               actually generated).

    Returns:
        :class:`DetectionReport` (a dataclass with a ``.summary()`` method).

    Example::

        report = misata.preview("A fintech with crypto wallets and 5k users")
        print(report.summary())

        if report.domain != "fintech":
            print("Refine the story:", report.warnings)
    """
    from misata.story_parser import StoryParser
    parser = StoryParser()
    parser.parse(story, default_rows=rows)
    return parser.detection_report()


# ---------------------------------------------------------------------------
# Streaming generation
# ---------------------------------------------------------------------------

def generate_stream(
    story: "Any",
    rows: int = 10_000,
    seed: "Optional[int]" = None,
    smart_correlations: bool = False,
) -> "Any":
    """Yield ``(table_name, batch_df)`` tuples without holding the dataset.

    Suitable for 10M+ row datasets that don't fit in memory at once.
    Each ``batch_df`` is a :class:`pandas.DataFrame` containing one generation
    batch for that table.

    ``story`` is a plain-English description, or a schema: a dict schema, a
    :class:`SchemaConfig`, a path to a YAML/JSON schema, or SQL DDL.

    Memory stays proportional to the parent tables, not the fact tables: a
    roll-up over one foreign-key hop (``customers.order_count``,
    ``orders.total`` from line items) is accumulated per parent while the
    child streams. Tables a whole-table pass needs (multi-hop roll-ups,
    cascades, group shares, lifecycles, composite keys) are still held, and
    those parents arrive after the batches of their children.

    Args:
        story:             Plain-English description of the dataset, or a schema.
        rows:              Default row count for the primary table.
        seed:              Optional random seed for reproducibility.
        smart_correlations: Auto-infer Pearson correlations between related
                           numeric columns.

    Yields:
        Tuple of ``(table_name, batch_df)``.

    Example::

        for table_name, batch in misata.generate_stream("A SaaS company", rows=1_000_000):
            batch.to_parquet(f"./output/{table_name}_{i}.parquet")
    """
    from misata.simulator import DataSimulator

    schema = _stream_schema(story, rows)
    if seed is not None:
        schema.seed = seed
    if smart_correlations:
        _infer_correlations(schema)

    sim = DataSimulator(schema)
    yield from sim.generate_all(bounded_memory=True)


def _stream_schema(story: "Any", rows: int) -> "Any":
    """A SchemaConfig from whatever generate_stream was given."""
    from misata.compat import from_dict_schema
    from misata.ddl import from_ddl
    from misata.schema import SchemaConfig
    from misata.yaml_schema import load_yaml_schema
    if isinstance(story, SchemaConfig):
        return story
    if isinstance(story, dict):
        return from_dict_schema(story)
    text = str(story)
    if "\n" not in text and text.lower().endswith((".yaml", ".yml", ".json")):
        import os
        if os.path.exists(text):
            return load_yaml_schema(text) if text.lower().endswith((".yaml", ".yml")) else from_dict_schema(
                __import__("json").load(open(text)))
    if "create table" in text.lower():
        return from_ddl(text, default_rows=rows)
    from misata.story_parser import StoryParser
    return StoryParser().parse(text, default_rows=rows)


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

def _run_simulation(
    schema: "SchemaConfig",
    custom_generators: "Optional[Dict[str, Dict[str, Any]]]" = None,
    strict: bool = True,
) -> "Dict[str, Any]":
    from misata.simulator import DataSimulator

    sim = DataSimulator(schema, custom_generators=custom_generators, strict=strict)
    return _collect_batches(sim.generate_all())


def _collect_batches(batches) -> "Dict[str, Any]":
    """Assemble ``(table, batch)`` pairs into whole tables.

    Batches are collected and concatenated once per table: concatenating on
    every batch copied the growing table each time, which made a 10M-row
    in-memory build quadratic (154 s, against 15 s streamed).
    """
    import pandas as pd

    parts: Dict[str, list] = {}
    for name, batch in batches:
        parts.setdefault(name, []).append(batch)
    return {name: (chunks[0] if len(chunks) == 1
                   else pd.concat(chunks, ignore_index=True))
            for name, chunks in parts.items()}


# (col_a_keywords, col_b_keywords, pearson_r)
_CORRELATION_RULES = [
    (["age"],                                            ["salary", "income", "compensation", "pay", "wage"],          0.45),
    (["experience", "tenure", "seniority"],              ["salary", "income", "compensation", "pay"],                  0.55),
    (["employee_count", "headcount", "team_size"],       ["revenue", "arr", "mrr", "gmv", "sales"],                    0.60),
    (["price", "unit_price", "avg_price"],               ["quantity", "units_sold", "order_count", "volume"],         -0.35),
    (["sessions", "visits", "page_views", "clicks"],     ["revenue", "spend", "amount", "sales"],                      0.50),
    (["support_tickets", "complaints", "issues_count"],  ["churn_risk", "churn_score", "churn_probability"],           0.40),
    (["discount_pct", "discount_rate"],                  ["quantity", "units_sold", "items"],                          0.30),
    (["nps_score", "satisfaction_score", "rating"],      ["retention_rate", "renewal_rate", "ltv"],                    0.55),
    (["loan_amount", "credit_limit", "credit_score"],    ["income", "salary", "annual_income"],                        0.50),
    (["portfolio_value", "balance", "account_balance"],  ["age", "tenure", "years_active"],                            0.40),
    (["fraud_score", "risk_score", "anomaly_score"],     ["amount", "transaction_amount", "value"],                    0.35),
    (["clv", "ltv", "lifetime_value"],                   ["tenure", "account_age", "membership_months"],               0.60),
]


def _infer_correlations(schema: "SchemaConfig") -> None:
    """Mutate schema in-place: add Pearson correlation specs for known column-name patterns."""
    for table in schema.tables:
        numeric_names = {
            c.name for c in schema.get_columns(table.name)
            if c.type in ("int", "float")
        }
        if len(numeric_names) < 2:
            continue

        existing_pairs: set = {
            (s["col_a"], s["col_b"]) for s in table.correlations
        } | {
            (s["col_b"], s["col_a"]) for s in table.correlations
        }

        for col_a_kws, col_b_kws, r in _CORRELATION_RULES:
            matched_a = [n for n in numeric_names if any(kw in n.lower() for kw in col_a_kws)]
            matched_b = [n for n in numeric_names if any(kw in n.lower() for kw in col_b_kws)]
            for a in matched_a:
                for b in matched_b:
                    if a != b and (a, b) not in existing_pairs:
                        table.correlations.append({"col_a": a, "col_b": b, "r": r})
                        existing_pairs.add((a, b))
                        existing_pairs.add((b, a))


# ---------------------------------------------------------------------------
# Top-level convenience functions
# ---------------------------------------------------------------------------

def generate(
    story: str,
    rows: int = 10_000,
    seed: "Optional[int]" = None,
    min_quality_score: "Optional[float]" = None,
    max_retries: int = 3,
    smart_correlations: bool = False,
    capsule: "Optional[str]" = None,
    verify: bool = False,
    strict: bool = False,
) -> "interpretation.SentenceResult":
    """One-liner: story → dict of DataFrames, with a report on the story.

    Parses the story with the rule-based StoryParser, generates data, and
    returns a ``{table_name: pd.DataFrame}`` mapping.  No API key required.

    The result's ``report`` is an :class:`misata.interpretation.Interpretation`
    listing every claim the sentence makes. Each count, rate and attribute
    claim is measured from the generated rows, so ``honored`` means the rows
    carry it, not only that a declaration was written. Every claim that is not
    honoured raises one :class:`misata.exceptions.MisataInterpretationWarning`.

    Args:
        story:             Plain-English description of the dataset.
        rows:              Default row count for the primary table.
        seed:              Optional random seed for reproducibility.
        min_quality_score: If set (0–100), generation retries until
                           ``FidelityChecker.overall_score`` meets the threshold
                           or ``max_retries`` is exhausted. The best result is
                           always returned.
        max_retries:       Maximum retry attempts when ``min_quality_score`` is
                           set (default 3).
        smart_correlations: If True, automatically infer and apply Pearson
                            correlations between semantically related numeric
                            columns (e.g. age↔salary, price↔quantity).
        strict:            If True, raise
                           :class:`misata.exceptions.MisataInterpretationError`
                           instead of returning data that leaves part of the
                           sentence unhonoured: before generating when the
                           parse already shows it, after generating when the
                           rows contradict a claim.

    Returns:
        :class:`misata.interpretation.SentenceResult`, a ``dict`` of table
        name → ``pd.DataFrame`` whose ``report`` holds the measured
        interpretation.

    Example::

        tables = misata.generate("A SaaS company with 5k users and 20% churn")
        print(tables["users"].head())

        # Quality-guaranteed generation
        tables = misata.generate("An ecommerce store", min_quality_score=80)

        # Auto-correlate numeric columns
        tables = misata.generate("An HR dataset", smart_correlations=True)

        # Refuse a sentence that is not honoured exactly
        tables = misata.generate("A SaaS company with 500 users and 12% churn", strict=True)
        print(tables.report.summary())
    """
    from misata.exceptions import MisataInterpretationError
    from misata.interpretation import SentenceResult, measure
    from misata.story_parser import StoryParser

    parser = StoryParser()
    schema = parser.parse(story, default_rows=rows)
    if seed is not None:
        schema.seed = seed
    parsed = parser.interpretation()
    if strict and parsed.not_honored:
        raise MisataInterpretationError(parsed)

    # Delegate to generate_from_schema: one pipeline, so every feature wired
    # there (priors, coherence passes, verify) applies to the story path too.
    tables = generate_from_schema(
        schema,
        min_quality_score=min_quality_score,
        max_retries=max_retries,
        smart_correlations=smart_correlations,
        capsule=capsule,
        verify=verify,
    )
    report = measure(parsed, tables, schema)
    _warn_measured_downgrades(parsed, report)
    if strict and report.not_honored:
        raise MisataInterpretationError(report)
    return SentenceResult(tables, report)


def _warn_measured_downgrades(parsed: "interpretation.Interpretation",
                              measured: "interpretation.Interpretation") -> None:
    """One warning per claim the rows contradict that parsing had not already refused.

    Parsing has warned about every claim it could not apply, so only claims
    whose measurement turned them into ``not_honored`` are new to the caller.
    """
    from misata.exceptions import MisataInterpretationWarning, warn

    for before, after in zip(parsed.claims, measured.claims, strict=True):
        if before.status != "not_honored" and after.status == "not_honored":
            warn(f"The sentence claim {after.text!r} does not hold in the generated rows: "
                 f"{after.reason}.", MisataInterpretationWarning)


def _attach_capsule(schema: "SchemaConfig", capsule_path: str) -> None:
    """Point the schema's realism config at a capsule file (see misata.capsules)."""
    from misata.schema import RealismConfig

    if schema.realism is None:
        object.__setattr__(schema, "realism", RealismConfig())
    object.__setattr__(schema.realism, "capsule_file", str(capsule_path))


def generate_from_schema(
    schema: "SchemaConfig",
    custom_generators: "Optional[Dict[str, Dict[str, Any]]]" = None,
    min_quality_score: "Optional[float]" = None,
    max_retries: int = 3,
    smart_correlations: bool = False,
    capsule: "Optional[str]" = None,
    verify: bool = False,
    strict: bool = True,
    preset: "Optional[str]" = None,
    seed: "Optional[int]" = None,
) -> "Dict[str, Any]":
    """Generate data from an already-built SchemaConfig.

    ``preset`` names the use case (``demo``, ``test``, ``load``, ``ml``,
    ``eval``) and fills in the realism defaults it needs; see
    :mod:`misata.presets`.

    Args:
        schema:            A SchemaConfig (from ``misata.parse()``, an LLM generator,
                           or built manually).
        custom_generators: Optional ``{table: {column: callable}}`` overrides.
                           Each callable receives ``(partial_df, context_tables)``
                           and returns an array of length ``len(partial_df)``.
        min_quality_score: If set (0–100), generation retries until the fidelity
                           score meets the threshold or ``max_retries`` is
                           exhausted. The best result is always returned.
        max_retries:       Maximum retry attempts when ``min_quality_score`` is set.
        smart_correlations: If True, automatically infer Pearson correlations
                            between semantically related numeric columns.
        verify:            If True, run :func:`misata.story_audit` on the result
                           and emit a warning for every unrepaired finding, so a
                           dataset that contradicts itself never ships silently.
        strict:            When True (default), declarations that cannot all hold
                           raise :class:`misata.feasibility.InfeasibleSchema`
                           before generation, naming every conflict with the
                           arithmetic that proves it. Set False for the older
                           behaviour, where the engine warns and then resolves
                           the conflict by overriding one of your declarations.
        seed:              Generate with this seed instead of the schema's own.
                           The schema passed in is left unchanged.

    Returns:
        Dict mapping table name → ``pd.DataFrame``.

    Example::

        schema = misata.parse("An ecommerce store")
        tables = misata.generate_from_schema(schema, min_quality_score=85)
    """
    import copy

    # A plain dict is the shape an LLM emits and the shape the MCP tool takes,
    # so it is the first thing anyone tries here. It used to reach the
    # validator untouched and die on `'dict' object has no attribute 'tables'`,
    # which tells the caller nothing about what to do instead. Convert it.
    if isinstance(schema, dict):
        from misata.compat import from_dict_schema
        schema = from_dict_schema(schema)
    # Presets, capsules and quality retries all adjust the schema; they work
    # on a copy so the caller's schema is never changed by generating from it.
    schema = schema.model_copy(deep=True, update={} if seed is None else {"seed": seed})

    if preset is not None or getattr(schema, "preset", None):
        from misata.presets import apply_preset
        schema = apply_preset(schema, preset or schema.preset)

    if smart_correlations:
        schema = copy.deepcopy(schema)
        _infer_correlations(schema)

    if capsule is not None:
        _attach_capsule(schema, capsule)

    def _verified(tables: "Dict[str, Any]") -> "Dict[str, Any]":
        if verify:
            from misata.coherence import story_audit
            from misata.exceptions import ConformanceWarning, warn
            report = story_audit(tables, schema)
            for f in report.findings:
                if not f.repaired:
                    warn(
                        f"story_audit [{f.severity}] {f.table}"
                        f"{'.' + f.column if f.column else ''}: {f.message}",
                        ConformanceWarning,
                    )
        return tables

    if min_quality_score is None:
        return _verified(_run_simulation(schema, custom_generators=custom_generators, strict=strict))

    from misata.reporting import FidelityChecker
    best_tables: "Optional[Dict[str, Any]]" = None
    best_score = -1.0
    base_seed = schema.seed or 0

    for attempt in range(max_retries + 1):
        if attempt > 0:
            schema.seed = base_seed + attempt
        tables = _run_simulation(schema, custom_generators=custom_generators, strict=strict)
        report = FidelityChecker().check_against_schema(tables, schema)
        if report.overall_score > best_score:
            best_score = report.overall_score
            best_tables = tables
        if report.overall_score >= min_quality_score:
            break

    return _verified(best_tables)  # type: ignore[arg-type]


def generate_more(
    tables: "Dict[str, Any]",
    schema: "SchemaConfig",
    n: int,
    seed: "Optional[int]" = None,
) -> "Dict[str, Any]":
    """Extend an existing dataset by generating additional rows.

    Generates ``n`` more rows per table, maintaining referential integrity with
    the existing data.  New rows are appended and the combined dataset returned.

    Args:
        tables: Existing ``{table_name: pd.DataFrame}`` dataset.
        schema: The ``SchemaConfig`` the original dataset was generated from.
        n:      Number of additional rows to generate for the primary table
                (child tables scale according to their original row ratios).
        seed:   Optional seed for the new batch (defaults to ``schema.seed + 1``
                for deterministic but distinct data).

    Returns:
        Dict mapping table name → merged ``pd.DataFrame`` (original + new rows).

    Example::

        tables = misata.generate("A fintech company with 1000 customers", seed=1)
        # Later — double the dataset without regenerating from scratch
        tables = misata.generate_more(tables, schema, n=1000, seed=2)
        print(len(tables["customers"]))  # 2000
    """
    import copy

    import pandas as pd
    from misata.simulator import DataSimulator

    # Build a fresh schema with the desired row counts, offset seed
    new_schema = copy.deepcopy(schema)
    if seed is not None:
        new_schema.seed = seed
    elif new_schema.seed is not None:
        new_schema.seed = new_schema.seed + 1

    # Scale each table proportionally to the requested n
    if new_schema.tables:
        primary = new_schema.tables[0]
        original_primary_count = primary.row_count or 1
        scale = n / original_primary_count
        for t in new_schema.tables:
            t.row_count = max(1, int((t.row_count or 1) * scale))

    sim = DataSimulator(new_schema)
    new_tables: Dict[str, Any] = {}
    for name, batch in sim.generate_all():
        if name in new_tables:
            new_tables[name] = pd.concat([new_tables[name], batch], ignore_index=True)
        else:
            new_tables[name] = batch

    # Merge with existing, re-index IDs to avoid collisions
    merged: Dict[str, Any] = {}
    for name in set(list(tables.keys()) + list(new_tables.keys())):
        existing = tables.get(name)
        new_df = new_tables.get(name)

        if existing is None:
            merged[name] = new_df
        elif new_df is None:
            merged[name] = existing
        else:
            # Offset integer PK-like columns in the new batch to avoid ID clashes
            if "id" in new_df.columns:
                try:
                    id_offset = int(existing["id"].max()) + 1
                    new_df = new_df.copy()
                    new_df["id"] = new_df["id"] + id_offset
                except Exception:
                    pass
            merged[name] = pd.concat([existing, new_df], ignore_index=True)

    return merged


def enrich_text(
    data: Any,
    *,
    column_name: Optional[str] = None,
    table_name: Optional[str] = None,
    text_type: Optional[str] = None,
    domain: Optional[str] = None,
    locale: str = "en_US",
    seed: Optional[int] = None,
    rng: Optional[Any] = None,
) -> Any:
    """Enrich textual columns or values with realistic domain-authentic text.

    Args:
        data: A pandas Series, DataFrame, numpy array, or list of values.
        column_name: Optional column name hint to guide semantic detection.
        table_name: Optional table name hint to guide domain context.
        text_type: Explicit text type (e.g. 'ticket_subject', 'resolution_notes',
            'product_description', 'transaction_memo', 'error_message',
            'clinical_notes', 'chief_complaint', 'discharge_instructions',
            'delivery_instructions', 'customer_feedback', 'churn_reason',
            'return_reason', 'audit_reason', 'address').
        domain: Optional domain hint (e.g. 'medical', 'finance', 'ecommerce', 'saas').
        locale: Target locale string (default 'en_US').
        seed: Reproducible integer random seed.
        rng: Optional pre-configured numpy random Generator.

    Returns:
        Enriched data matching the input type (Series, DataFrame, or ndarray).
    """
    from misata.realism import enrich_text as _enrich_text
    return _enrich_text(
        data,
        column_name=column_name,
        table_name=table_name,
        text_type=text_type,
        domain=domain,
        locale=locale,
        seed=seed,
        rng=rng,
    )


def generate_diff(
    schema: "SchemaConfig",
    existing_dir: "Union[str, Path]",
    new_rows: "Optional[Dict[str, int]]" = None,
    seed: "Optional[int]" = None,
    output_dir: "Optional[Union[str, Path]]" = None,
) -> "Dict[str, Any]":
    """Generate additional rows that append cleanly to existing CSVs.

    Reads PKs from ``existing_dir`` to determine the maximum existing ID per
    table, generates new rows with PKs offset above that max, and returns the
    new-rows-only DataFrames. Referential integrity is maintained: FKs in new
    child rows reference only new parent rows (generated in this call) — they
    do not cross-reference the existing data.

    Args:
        schema:       The ``SchemaConfig`` used to generate the original dataset.
        existing_dir: Directory containing existing ``<table_name>.csv`` files.
        new_rows:     Per-table row counts for the new batch, e.g.
                      ``{"orders": 500, "order_items": 2000}``.  Defaults to the
                      row counts in ``schema``.
        seed:         Seed for the new batch (defaults to ``schema.seed + 10``).
        output_dir:   If given, write the new-rows CSVs there.

    Returns:
        Dict mapping table name → ``pd.DataFrame`` of **new rows only**.
        PKs are guaranteed not to overlap with any ID found in ``existing_dir``.

    Example::

        # Day 1: generate base dataset
        tables = misata.generate_from_schema(schema, seed=1)
        misata.to_csv(tables, "./data/")

        # Day 2: generate incremental rows, safe to append
        new_rows = misata.generate_diff(schema, "./data/", new_rows={"customers": 200})
        for name, df in new_rows.items():
            df.to_csv(f"./data/{name}_delta.csv", index=False)
    """
    import copy
    from pathlib import Path as _Path

    import pandas as pd
    from misata.simulator import DataSimulator

    existing_dir = _Path(existing_dir)
    new_schema = copy.deepcopy(schema)
    new_schema.seed = seed if seed is not None else ((schema.seed or 0) + 10)

    # Override row counts if caller specified
    if new_rows:
        for t in new_schema.tables:
            if t.name in new_rows:
                t.row_count = new_rows[t.name]

    # Read existing max PKs per table to compute offsets
    pk_offsets: Dict[str, int] = {}
    for t in new_schema.tables:
        csv_path = existing_dir / f"{t.name}.csv"
        if not csv_path.exists():
            continue
        try:
            # Look for integer PK-like columns
            full = pd.read_csv(csv_path, usecols=lambda c: c.lower() in (
                "id", f"{t.name}_id", f"{t.name[:-1]}_id"  # naive PK heuristic
            ))
            if not full.empty:
                col = full.columns[0]
                pk_offsets[t.name] = int(pd.to_numeric(full[col], errors="coerce").max()) + 1
        except Exception:
            pass

    sim = DataSimulator(new_schema)
    new_tables: Dict[str, Any] = {}
    for name, batch in sim.generate_all():
        if name in new_tables:
            new_tables[name] = pd.concat([new_tables[name], batch], ignore_index=True)
        else:
            new_tables[name] = batch

    # Apply PK offsets so new IDs don't collide with existing rows.
    # First pass: offset PKs.
    for name, df in new_tables.items():
        offset = pk_offsets.get(name, 0)
        if offset == 0:
            continue
        for col in df.columns:
            if col.lower() in ("id", f"{name}_id", f"{name[:-1]}_id"):
                try:
                    df[col] = df[col] + offset
                except Exception:
                    pass
        new_tables[name] = df

    # Second pass: offset FK columns in child tables so they still point at
    # the shifted parent PKs (child FK = parent PK offset, not child's own offset).
    for rel in new_schema.relationships:
        parent_offset = pk_offsets.get(rel.parent_table, 0)
        if parent_offset == 0:
            continue
        child_df = new_tables.get(rel.child_table)
        if child_df is None:
            continue
        fk_col = rel.child_key
        if fk_col in child_df.columns:
            try:
                child_df[fk_col] = child_df[fk_col] + parent_offset
                new_tables[rel.child_table] = child_df
            except Exception:
                pass

    if output_dir is not None:
        out = _Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        for name, df in new_tables.items():
            df.to_csv(out / f"{name}.csv", index=False)

    return new_tables


# ---------------------------------------------------------------------------
# Public API, loaded on first use
# ---------------------------------------------------------------------------
#
# ``import misata`` binds the convenience functions above and nothing else.
# Every other public name maps to the module that defines it and is imported
# the first time it is read (PEP 562), so a caller pays for pandas, scipy, the
# LLM clients or the solver only when it touches something that needs them.
# The ``TYPE_CHECKING`` block repeats the table for type checkers and editors;
# tests/test_import_cost.py keeps the two in step.


def _exports(module: str, *names: str) -> Dict[str, Tuple[str, str]]:
    return {name: (module, name) for name in names}


#: Public name -> (defining module, attribute of that module).
_LAZY: Dict[str, Tuple[str, str]] = {
    **_exports("misata.schema", "Column", "Constraint", "NoiseConfig", "GroupShares",
        "WaterfallIdentity", "OutcomeCurve", "RateCurve", "RealismConfig", "Relationship",
        "ScenarioEvent", "SchemaConfig", "Table", "Process"),
    **_exports("misata.simulator", "DataSimulator", "GenerationResult"),
    **_exports("misata.story_parser", "StoryParser", "DetectionReport"),
    **_exports("misata.llm_parser", "LLMSchemaGenerator"),
    **_exports("misata.validation", "SchemaValidationError", "validate_schema", "validate_data",
        "validate_csv", "CsvValidationReport"),
    **_exports("misata.outcome_builder", "OutcomeCurveBuilder", "RateCurveBuilder"),
    **_exports("misata.conformance", "conformance_preview", "ConformancePreview",
        "CurvePreview", "PeriodPreview"),
    **_exports("misata.timeseries", "generate_timeseries", "TimeSeriesConfig",
        "TimeSeriesGenerator", "Trend", "Seasonality", "Anomaly"),
    **_exports("misata.engines", "FactEngine"),
    **_exports("misata.generators", "TextGenerator"),
    **_exports("misata.generators.base", "BaseGenerator", "IntegerGenerator", "FloatGenerator",
        "BooleanGenerator", "CategoricalGenerator", "DateGenerator", "ForeignKeyGenerator",
        "GeneratorFactory", "ConditionalCategoricalGenerator", "CONDITIONAL_LOOKUPS",
        "create_conditional_generator"),
    **_exports("misata.constraints", "BaseConstraint", "SumConstraint", "RangeConstraint",
        "UniqueConstraint", "NotNullConstraint", "RatioConstraint", "ConstraintEngine",
        "InequalityConstraint", "ColumnRangeConstraint"),
    **_exports("misata.context", "GenerationContext"),
    **_exports("misata.exceptions", "ColumnGenerationError", "ConfigurationError",
        "ConformanceWarning", "ExportError", "LLMError", "MisataError", "MisataWarning"),
    **_exports("misata.export", "to_parquet", "to_duckdb", "to_jsonl", "to_sql", "to_arrow",
        "to_seed_sql", "to_polars", "decode_json_columns"),
    **_exports("misata.compat", "from_dict_schema", "verify_integrity", "IntegrityReport"),
    **_exports("misata.validator", "ValidationReport"),
    "validate_domain": ("misata.validator", "validate"),
    **_exports("misata.smart_values", "SmartValueGenerator"),
    **_exports("misata.noise", "NoiseInjector", "add_noise"),
    **_exports("misata.customization", "Customizer", "ColumnOverride"),
    **_exports("misata.quality", "DataQualityChecker", "check_quality"),
    **_exports("misata.coherence", "coherence_audit", "story_audit", "CoherenceReport",
        "CoherenceFinding"),
    **_exports("misata.vocab_validator", "validate_vocabulary", "ValidationResult"),
    **_exports("misata.capsule_registry", "install_capsule", "load_registry_capsule",
        "registry_names"),
    **_exports("misata.evalpack", "build_evalpack", "EvalPackResult", "EvalQuestion"),
    **_exports("misata.templates.library", "load_template", "list_templates"),
    **_exports("misata.db", "seed_database", "seed_database_sqlalchemy",
        "seed_from_sqlalchemy_models", "SeedReport", "load_tables_from_db"),
    **_exports("misata.introspect", "schema_from_db", "schema_from_sqlalchemy"),
    **_exports("misata.profiles", "DistributionProfile", "get_profile", "list_profiles",
        "generate_with_profile"),
    **_exports("misata.recipes", "RecipeSpec", "RunManifest", "load_recipe"),
    **_exports("misata.reporting", "build_oracle_report", "DataCard", "FidelityChecker",
        "GenerationReportBundle", "PrivacyAnalyzer", "analyze_generation"),
    **_exports("misata.assets", "AssetStore", "KaggleAssetIngestor", "KaggleDatasetDescriptor",
        "LicensePolicy"),
    **_exports("misata.domain_capsule", "AssetProvenance", "DomainCapsule", "VocabularyAsset"),
    **_exports("misata.vocabulary", "SemanticVocabularyGenerator"),
    **_exports("misata.kaggle_integration", "enrich_from_kaggle", "kaggle_find",
        "kaggle_status", "detect_column_assets", "EnrichmentResult"),
    "ingest_csv_vocab": ("misata.kaggle_integration", "ingest_csv"),
    **_exports("misata.documents", "DocumentTemplate", "generate_documents",
        "list_document_templates"),
    **_exports("misata.yaml_schema", "load_yaml_schema", "save_yaml_schema",
        "MISATA_YAML_TEMPLATE", "json_schema", "JSON_SCHEMA_URL"),
    **_exports("misata.workflows", "WORKFLOW_PRESETS", "WorkflowEngine"),
    **_exports("misata.locales", "detect_locale", "detect_locale_from_story", "get_locale_pack",
        "LocaleRegistry", "LOCALE_PACKS"),
    **_exports("misata.locales.packs", "LocalePack"),
    **_exports("misata.profiler", "mimic", "DataProfiler"),
    **_exports("misata.fidelity", "fidelity_report", "FidelityReport", "privacy_report",
        "PrivacyReport"),
    **_exports("misata.tells", "realism_report", "RealismReport"),
    **_exports("misata.plugins", "generator", "register_generator", "GenContext"),
    **_exports("misata.process", "simulate_process", "process_audit", "to_xes"),
    **_exports("misata.django_import", "from_django"),
    **_exports("misata.presets", "apply_preset", "PRESETS"),
    **_exports("misata.ddl", "from_ddl"),
    **_exports("misata.fingerprint", "fingerprint"),
    **_exports("misata.attestation", "Attestation", "AttestationError", "attest"),
    **_exports("misata.rules.check", "check", "CheckReport"),
    **_exports("misata.explain", "Explanation", "explain"),
    **_exports("misata.solve", "DbtDuckDBRunner", "PythonRunner", "SolveResult", "SQLRunner",
        "Target", "solve"),
    **_exports("misata.publish", "HubRelease", "prepare_hub_release", "publish_to_hub"),
}

if TYPE_CHECKING:
    from misata import interpretation
    from misata.schema import (
        Column, Constraint, NoiseConfig, GroupShares, WaterfallIdentity, OutcomeCurve,
        RateCurve, RealismConfig, Relationship, ScenarioEvent, SchemaConfig, Table, Process,
    )
    from misata.simulator import DataSimulator, GenerationResult
    from misata.story_parser import StoryParser, DetectionReport
    from misata.llm_parser import LLMSchemaGenerator
    from misata.validation import (
        SchemaValidationError, validate_schema, validate_data, validate_csv, CsvValidationReport,
    )
    from misata.outcome_builder import OutcomeCurveBuilder, RateCurveBuilder
    from misata.conformance import (
        conformance_preview, ConformancePreview, CurvePreview, PeriodPreview,
    )
    from misata.timeseries import (
        generate_timeseries, TimeSeriesConfig, TimeSeriesGenerator, Trend, Seasonality, Anomaly,
    )
    from misata.engines import FactEngine
    from misata.generators import TextGenerator
    from misata.generators.base import (
        BaseGenerator, IntegerGenerator, FloatGenerator, BooleanGenerator, CategoricalGenerator,
        DateGenerator, ForeignKeyGenerator, GeneratorFactory, ConditionalCategoricalGenerator,
        CONDITIONAL_LOOKUPS, create_conditional_generator,
    )
    from misata.constraints import (
        BaseConstraint, SumConstraint, RangeConstraint, UniqueConstraint, NotNullConstraint,
        RatioConstraint, ConstraintEngine, InequalityConstraint, ColumnRangeConstraint,
    )
    from misata.context import GenerationContext
    from misata.exceptions import (
        ColumnGenerationError, ConfigurationError, ConformanceWarning, ExportError, LLMError,
        MisataError, MisataWarning,
    )
    from misata.export import (
        to_parquet, to_duckdb, to_jsonl, to_sql, to_arrow, to_seed_sql, to_polars,
        decode_json_columns,
    )
    from misata.compat import from_dict_schema, verify_integrity, IntegrityReport
    from misata.validator import ValidationReport, validate as validate_domain
    from misata.smart_values import SmartValueGenerator
    from misata.noise import NoiseInjector, add_noise
    from misata.customization import Customizer, ColumnOverride
    from misata.quality import DataQualityChecker, check_quality
    from misata.coherence import coherence_audit, story_audit, CoherenceReport, CoherenceFinding
    from misata.vocab_validator import validate_vocabulary, ValidationResult
    from misata.capsule_registry import install_capsule, load_registry_capsule, registry_names
    from misata.evalpack import build_evalpack, EvalPackResult, EvalQuestion
    from misata.templates.library import load_template, list_templates
    from misata.db import (
        seed_database, seed_database_sqlalchemy, seed_from_sqlalchemy_models, SeedReport,
        load_tables_from_db,
    )
    from misata.introspect import schema_from_db, schema_from_sqlalchemy
    from misata.profiles import (
        DistributionProfile, get_profile, list_profiles, generate_with_profile,
    )
    from misata.recipes import RecipeSpec, RunManifest, load_recipe
    from misata.reporting import (
        build_oracle_report, DataCard, FidelityChecker, GenerationReportBundle, PrivacyAnalyzer,
        analyze_generation,
    )
    from misata.assets import (
        AssetStore, KaggleAssetIngestor, KaggleDatasetDescriptor, LicensePolicy,
    )
    from misata.domain_capsule import AssetProvenance, DomainCapsule, VocabularyAsset
    from misata.vocabulary import SemanticVocabularyGenerator
    from misata.kaggle_integration import (
        enrich_from_kaggle, kaggle_find, kaggle_status, detect_column_assets, EnrichmentResult,
        ingest_csv as ingest_csv_vocab,
    )
    from misata.documents import DocumentTemplate, generate_documents, list_document_templates
    from misata.yaml_schema import (
        load_yaml_schema, save_yaml_schema, MISATA_YAML_TEMPLATE, json_schema, JSON_SCHEMA_URL,
    )
    from misata.workflows import WORKFLOW_PRESETS, WorkflowEngine
    from misata.locales import (
        detect_locale, detect_locale_from_story, get_locale_pack, LocaleRegistry, LOCALE_PACKS,
    )
    from misata.locales.packs import LocalePack
    from misata.profiler import mimic, DataProfiler
    from misata.fidelity import fidelity_report, FidelityReport, privacy_report, PrivacyReport
    from misata.tells import realism_report, RealismReport
    from misata.plugins import generator, register_generator, GenContext
    from misata.process import simulate_process, process_audit, to_xes
    from misata.django_import import from_django
    from misata.presets import apply_preset, PRESETS
    from misata.ddl import from_ddl
    from misata.fingerprint import fingerprint
    from misata.attestation import Attestation, AttestationError, attest
    from misata.rules.check import check, CheckReport
    from misata.explain import Explanation, explain
    from misata.solve import DbtDuckDBRunner, PythonRunner, SolveResult, SQLRunner, Target, solve
    from misata.publish import HubRelease, prepare_hub_release, publish_to_hub
    from misata import spark as spark


def __getattr__(name: str) -> Any:
    """Import a public name, or a submodule, the first time it is read."""
    target = _LAZY.get(name)
    if target is not None:
        module, attribute = target
        value = getattr(importlib.import_module(module), attribute)
    elif (name.isidentifier() and not name.startswith("__")
          and importlib.util.find_spec(f"{__name__}.{name}") is not None):
        value = importlib.import_module(f"{__name__}.{name}")
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value


def __dir__() -> List[str]:
    return sorted(set(globals()) | set(_LAZY) | set(__all__))


class _Package(types.ModuleType):
    """The ``misata`` module, keeping exported functions bound over same-named submodules.

    Importing a submodule binds it on its package under its own name, so a
    plain ``import misata.solve`` anywhere would replace the exported ``solve``
    function with the module. ``explain`` and ``fingerprint`` share the same
    shape. A name in the export table keeps the object it exports.
    """

    def __setattr__(self, name: str, value: Any) -> None:
        target = _LAZY.get(name)
        if target is not None and isinstance(value, types.ModuleType) and value.__name__ == target[0]:
            value = getattr(value, target[1])
        super().__setattr__(name, value)


sys.modules[__name__].__class__ = _Package


__all__ = [
    # One-liners
    "parse",
    "preview",
    "generate",
    "generate_stream",
    "generate_from_schema",
    "generate_more",
    "from_ddl",
    "fingerprint",
    "mimic",
    "DataProfiler",
    "fidelity_report",
    "FidelityReport",
    "privacy_report",
    "PrivacyReport",
    "realism_report",
    "RealismReport",
    "generator",
    "register_generator",
    "GenContext",
    "Process",
    "simulate_process",
    "process_audit",
    "to_xes",
    "from_django",
    "apply_preset",
    "PRESETS",
    "from_dict_schema",
    "verify_integrity",
    "IntegrityReport",
    # Core
    "Column",
    "Constraint",
    "NoiseConfig",
    "GroupShares",
    "WaterfallIdentity",
    "OutcomeCurve",
    "RateCurve",
    "RealismConfig",
    "Relationship",
    "ScenarioEvent",
    "SchemaConfig",
    "Table",
    "DataSimulator",
    "GenerationResult",
    "FactEngine",
    # Outcome curve SDK
    "OutcomeCurveBuilder",
    "RateCurveBuilder",
    "conformance_preview",
    "build_evalpack",
    "EvalPackResult",
    "EvalQuestion",
    "ConformancePreview",
    "CurvePreview",
    "PeriodPreview",
    # Parsers
    "StoryParser",
    "DetectionReport",
    "LLMSchemaGenerator",
    # Validation
    "SchemaValidationError",
    "validate_schema",
    "validate_data",
    "validate_csv",
    "CsvValidationReport",
    # Time-series
    "generate_timeseries",
    "TimeSeriesConfig",
    "TimeSeriesGenerator",
    "Trend",
    "Seasonality",
    "Anomaly",
    # Generators
    "TextGenerator",
    "BaseGenerator",
    "IntegerGenerator",
    "FloatGenerator",
    "BooleanGenerator",
    "CategoricalGenerator",
    "DateGenerator",
    "ForeignKeyGenerator",
    "GeneratorFactory",
    "ConditionalCategoricalGenerator",
    "CONDITIONAL_LOOKUPS",
    "create_conditional_generator",
    # Constraints
    "BaseConstraint",
    "SumConstraint",
    "RangeConstraint",
    "UniqueConstraint",
    "NotNullConstraint",
    "RatioConstraint",
    "ConstraintEngine",
    # Context
    "GenerationContext",
    # Exceptions
    "MisataError",
    "MisataWarning",
    "ConformanceWarning",
    "ColumnGenerationError",
    "LLMError",
    "ConfigurationError",
    "ExportError",
    # Smart Values
    "SmartValueGenerator",
    # Distribution Profiles
    "DistributionProfile",
    "get_profile",
    "list_profiles",
    "generate_with_profile",
    # Recipes
    "RecipeSpec",
    "RunManifest",
    "load_recipe",
    "PrivacyAnalyzer",
    "FidelityChecker",
    "DataCard",
    "GenerationReportBundle",
    "analyze_generation",
    "build_oracle_report",
    "WorkflowEngine",
    "WORKFLOW_PRESETS",
    "AssetStore",
    "KaggleAssetIngestor",
    "KaggleDatasetDescriptor",
    "LicensePolicy",
    "AssetProvenance",
    "VocabularyAsset",
    "DomainCapsule",
    "SemanticVocabularyGenerator",
    # Document generation
    "DocumentTemplate",
    "generate_documents",
    "list_document_templates",
    # YAML schema
    "load_yaml_schema",
    "save_yaml_schema",
    "MISATA_YAML_TEMPLATE",
    "json_schema",
    "JSON_SCHEMA_URL",
    # Constraints
    "InequalityConstraint",
    "ColumnRangeConstraint",
    # Kaggle enrichment
    "enrich_from_kaggle",
    "ingest_csv_vocab",
    "kaggle_find",
    "kaggle_status",
    "detect_column_assets",
    "EnrichmentResult",
    # ML-ready features
    "NoiseInjector",
    "add_noise",
    "Customizer",
    "ColumnOverride",
    # Text realism & enrichment
    "enrich_text",
    # Quality
    "DataQualityChecker",
    "check_quality",
    "attest",
    "check",
    "CheckReport",
    "explain",
    "Explanation",
    "solve",
    "HubRelease",
    "prepare_hub_release",
    "publish_to_hub",
    "SolveResult",
    "Target",
    "SQLRunner",
    "PythonRunner",
    "DbtDuckDBRunner",
    "Attestation",
    "AttestationError",
    "coherence_audit",
    "story_audit",
    "CoherenceReport",
    "CoherenceFinding",
    "validate_vocabulary",
    "ValidationResult",
    "install_capsule",
    "load_registry_capsule",
    "registry_names",
    # Templates
    "load_template",
    "list_templates",
    # Export
    "to_parquet",
    "to_duckdb",
    "to_jsonl",
    "to_polars",
    "to_sql",
    "to_seed_sql",
    "to_arrow",
    "decode_json_columns",
    # Domain validation
    "validate_domain",
    "ValidationReport",
    # Spark / Delta Lake
    "spark",
    # DB seeding
    "seed_database",
    "seed_database_sqlalchemy",
    "seed_from_sqlalchemy_models",
    "SeedReport",
    "load_tables_from_db",
    "schema_from_db",
    "schema_from_sqlalchemy",
    # Localisation
    "detect_locale",
    "detect_locale_from_story",
    "get_locale_pack",
    "LocaleRegistry",
    "LocalePack",
    "LOCALE_PACKS",
]
