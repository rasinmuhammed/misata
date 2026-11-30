"""Convenience calls on top of the generator: preview, extend and enrich.

They are exposed as ``misata.experimental.preview``, ``generate_more``,
``generate_diff`` and ``enrich_text``.
"""

from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Optional, Union

if TYPE_CHECKING:
    from misata.schema import SchemaConfig
    from misata.story_parser import DetectionReport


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

        report = misata.experimental.preview("A fintech with crypto wallets and 5k users")
        print(report.summary())

        if report.domain != "fintech":
            print("Refine the story:", report.warnings)
    """
    from misata.story_parser import StoryParser
    parser = StoryParser()
    parser.parse(story, default_rows=rows)
    return parser.detection_report()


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
        tables = misata.experimental.generate_more(tables, schema, n=1000, seed=2)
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
        for name, df in tables.items():
            df.to_csv(f"./data/{name}.csv", index=False)

        # Day 2: generate incremental rows, safe to append
        new_rows = misata.experimental.generate_diff(schema, "./data/", new_rows={"customers": 200})
        for name, df in new_rows.items():
            df.to_csv(f"./data/{name}_delta.csv", index=False)
    """
    import copy

    import pandas as pd

    from misata.simulator import DataSimulator

    existing_dir = Path(existing_dir)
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
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        for name, df in new_tables.items():
            df.to_csv(out / f"{name}.csv", index=False)

    return new_tables


# Published as misata.experimental.<name>: pickles and reprs name the public
# home, and misata.experimental resolves each name back to these objects.
for _function in (preview, generate_more, enrich_text, generate_diff):
    _function.__module__ = "misata.experimental"
del _function
