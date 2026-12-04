"""Misata MCP server.

Thin protocol shim that exposes Misata's public API to AI agents over
the Model Context Protocol. The server runs over stdio and registers
nine tools that map onto the existing :mod:`misata` functions:

Design a schema, get data
    ``generate_from_schema``  (primary: the agent designs the schema,
                               Misata guarantees the math)
    ``generate_dataset``      (from one sentence; Misata's parser designs it)

Look before you generate
    ``list_domains`` · ``preview_story`` · ``inspect_schema``

Prove the result holds
    ``audit_dataset``    (coherence: reader-visible contradictions, scored)
    ``validate_domain``  (physiologically / financially impossible values)
    ``validate_yaml``    (will this schema generate at all?)

Fill a real database
    ``seed_database``  (plans by default; writes only on apply=true)

Both generation tools already fold a coherence score and, where a
``__domain__`` is declared, a domain-validation pass into their own
response, so an agent gets a realism read-out without a second call.

This module is part of Misata itself (not a separate package) because
the server is a *protocol adapter*, not a new product. It calls the
library directly with no HTTP boundary, so version skew is impossible.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, cast

# FastMCP has lived in two places across `mcp` releases, so both are tried and
# neither is pinned: an upstream namespace change must not stop the server
# importing.
#
# Every `mcp` import sits inside this guard, including `mcp.types`. `mcp` is an
# optional extra, so a plain `pip install misata` leaves it absent, and the
# install hint below is the one thing a person in that position can act on,
# so nothing may import ahead of it.
_INSTALL_HINT = (
    "The MCP extra is not installed, or this version of `mcp` does not expose "
    "FastMCP at mcp.server.fastmcp or mcp.server. Install it with:\n\n"
    "    pip install \"misata[mcp]\"\n"
)

try:
    from mcp.types import ToolAnnotations

    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError:  # pragma: no cover - import-time guard
        from mcp.server import FastMCP
except ImportError as exc:  # pragma: no cover - import-time guard
    raise ImportError(_INSTALL_HINT) from exc

import misata  # noqa: E402 - must follow the mcp import guard
from misata._shared import prune_config_for_skip  # noqa: E402
from misata.compat import from_dict_schema  # noqa: E402
from misata.mcp.workspace import ROOTS_ENV_VAR, PathNotAllowedError, confine  # noqa: E402
from misata.story_parser import StoryParser  # noqa: E402


mcp = FastMCP(
    "misata",
    instructions=(
        "Misata generates realistic, referentially-intact multi-table synthetic data — "
        "no real data, no ML model, fully seeded. Use it whenever a user needs test data, "
        "a seeded database, demo data, fixtures, or a relational dataset shaped to "
        "specific outcomes (a revenue curve, a fraud rate, exact monthly aggregates). "
        "Division of labour: YOU are good at designing schemas; Misata is good at "
        "guaranteeing the math (FK integrity, exact aggregates, distributions, "
        "reproducibility). So when you know — or can design — the tables and columns the "
        "user needs, call generate_from_schema with a schema dict: that is the primary "
        "tool, and it returns a per-relationship integrity verification you can show the "
        "user. Use generate_dataset(story) only for quick one-sentence requests where "
        "Misata's own parser should design the schema (18 curated domains + structural "
        "composition for unknown ones; preview_story shows the interpretation first). "
        "To fill a real development database, use seed_database with a connection "
        "string: it reads the schema from the database itself, inserts parents before "
        "children, and verifies every foreign key against the database afterwards. It "
        "PLANS BY DEFAULT — show the user the plan, and only re-call with apply=true "
        "once they agree; never pass apply=true on a first call, and never choose "
        "truncate (which destroys data) on the user's behalf. "
        "AFTER generating, the response already carries a coherence score (0-100) "
        "and its findings: a low score means the schema is missing realism "
        "structure (correlations, profiles, time_series, state machines), so read "
        "it and revise the schema rather than the rows. audit_dataset re-runs "
        "that check on any folder of CSVs, and validate_domain flags values that "
        "are physiologically or financially impossible for a stated domain. "
        "FOR INSTANT TESTING & SQL VERIFICATION: Use create_sandbox to spin up an "
        "isolated SQLite test database pre-seeded with referentially-intact tables "
        "and get back the db_url and DDL instantly. Use query_sandbox to execute "
        "read-only verification queries against the sandbox directly."
    ),
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _domain_catalogue() -> List[Dict[str, Any]]:
    """Build the public list of domains, with one canonical sample story each."""
    samples = {
        "saas": "A SaaS company with 5k users and 20% churn",
        "ecommerce": "An ecommerce store with 10k orders and seasonal peaks",
        "fintech": "A fintech with 5k customers and 50k payments",
        "healthcare": "A healthcare clinic with 1k patients and doctors",
        "marketplace": "A freelance marketplace with sellers and buyers",
        "logistics": "A logistics fleet with drivers, vehicles, and shipments",
        "hr": "An HR system with 500 employees and payroll",
        "social": "A social media app with creators, posts, and reels",
        "realestate": "A real estate platform with property listings and agents",
        "pharma": "A pharma research company with clinical trials",
        "fooddelivery": "A food delivery app with restaurants, couriers, and orders",
        "edtech": "An edtech platform with courses, students, and quizzes",
        "gaming": "A gaming platform with players, matches, and achievements",
        "crm": "A CRM with companies, contacts, and a deals pipeline",
        "crypto": "A crypto exchange with wallets and blockchain transactions",
        "insurance": "An insurance company with policies and claims",
        "travel": "A travel booking platform with hotels and flights",
        "streaming": "A Netflix-like streaming service with subscribers",
    }
    return [
        {
            "domain": domain,
            "keywords": list(keywords),
            "sample_story": samples.get(domain, ""),
        }
        for domain, keywords in StoryParser.DOMAIN_KEYWORDS.items()
    ]


def _df_preview(df, n: int = 5) -> List[Dict[str, Any]]:
    """Return up to N rows as JSON-safe dicts."""
    rows = json.loads(df.head(n).to_json(orient="records", date_format="iso", default_handler=str))
    return cast(List[Dict[str, Any]], rows)


def _load_csv_dir(path: str):
    """Read every ``*.csv`` in a directory into a ``{table: DataFrame}`` map.

    The output of both generation tools is a directory of CSVs, so this is
    how ``audit_dataset`` and ``validate_domain`` pick that output back up.
    """
    import pandas as pd

    folder = confine(path)
    if not folder.is_dir():
        raise NotADirectoryError(f"{path!r} is not a directory")
    csvs = sorted(folder.glob("*.csv"))
    if not csvs:
        raise FileNotFoundError(f"no .csv files in {path!r}")
    return {p.stem: pd.read_csv(p) for p in csvs}


_DEFAULT_SANDBOX = Path(".misata") / "sandbox.db"
_MAX_ROWS = 10_000

_OUTPUT_DIR_HINT = (
    "Use a writable directory inside the server's workspace, or omit output_dir "
    "to write to a fresh temporary directory."
)


def _output_dir(output_dir: Optional[str]) -> Path:
    """Resolve and create the directory a generation tool writes into.

    Raises:
        PathNotAllowedError: ``output_dir`` is outside the allowed roots.
        OSError: the directory could not be created.
    """
    if not output_dir:
        return Path(tempfile.mkdtemp(prefix="misata-mcp-"))
    path = confine(output_dir)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _coherence_block(tables, *, schema=None, top: int = 8) -> Dict[str, Any]:
    """A compact coherence read-out for a generation response.

    Full detail lives in ``audit_dataset``; this is the "is anything visibly
    wrong, and how wrong" summary an agent should act on without a second
    round trip. A score under ~85 means the schema is missing realism
    structure, not that individual rows need patching.
    """
    try:
        report = misata.coherence_audit(tables, schema=schema)
    except Exception as exc:  # noqa: BLE001 - never let the audit break a good generation
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"}
    d = report.to_dict()
    findings = d.get("findings") or []
    return {
        "available": True,
        "score": d.get("score"),
        "clean": d.get("clean"),
        "counts": d.get("counts"),
        "summary": report.summary(),
        "findings": findings[:top],
        "findings_truncated": max(0, len(findings) - top),
    }


_VALIDATION_DOMAINS = frozenset({"clinical_trial", "clinical", "financial", "fintech"})


def _domain_block(tables, domain: str) -> Dict[str, Any]:
    """Domain validation for a generation response, when a ``__domain__`` was declared."""
    if domain not in _VALIDATION_DOMAINS:
        return {
            "available": False,
            "reason": (
                f"__domain__ {domain!r} has no validation rules; "
                f"use one of {sorted(_VALIDATION_DOMAINS)} to get a plausibility check."
            ),
        }
    from misata.validator import validate

    try:
        report = validate(tables, domain=domain)
    except Exception as exc:  # noqa: BLE001 - the plausibility check is advisory
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"}
    d = report.to_dict() if hasattr(report, "to_dict") else {}
    return {
        "available": True,
        "domain": domain,
        "passed": report.passed,
        "summary": report.summary(),
        "errors": d.get("errors", getattr(report, "errors", [])),
        "warnings": d.get("warnings", getattr(report, "warnings", [])),
    }


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


def _tool_error(exc: Exception, suggestion: str) -> Dict[str, Any]:
    """Return a structured error payload instead of raising — keeps agents recoverable."""
    message = str(exc)
    errors = getattr(exc, "errors", None)
    if callable(errors):
        # pydantic: keep the sentences an agent can act on ("did you mean
        # 'lambda'?"), drop the type tags and documentation links around them.
        try:
            message = "; ".join(str(e.get("msg", "")).removeprefix("Value error, ")
                                for e in errors()) or message
        except Exception:  # noqa: BLE001 - an unexpected errors() shape keeps the plain message
            pass
    return {
        "ok": False,
        "error": type(exc).__name__,
        "message": message,
        "suggestion": suggestion,
    }


# Reads the bundled domain catalogue. Touches nothing.
@mcp.tool(
    title="List built-in domains",
    annotations=ToolAnnotations(
        title="List built-in domains",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
def list_domains() -> Dict[str, Any]:
    """List the 18 built-in business domains Misata can generate from natural language.

    Each domain has trigger keywords and a sample story you can pass to
    ``preview_story`` or ``generate_dataset``. Use this when the user asks
    "what kinds of data can you generate?" or to suggest a story format.
    """
    try:
        return {
            "ok": True,
            "count": len(StoryParser.DOMAIN_KEYWORDS),
            "domains": _domain_catalogue(),
        }
    except Exception as exc:  # noqa: BLE001 - a tool returns every failure as a structured error
        return _tool_error(exc, "This should never fail — please report a bug at https://github.com/rasinmuhammed/misata/issues")


# Parses a sentence into a schema and shows the interpretation. Generates no data and writes nothing.
@mcp.tool(
    title="Preview how a story is interpreted",
    annotations=ToolAnnotations(
        title="Preview how a story is interpreted",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=True,
    ),
)
def preview_story(story: str, rows: int = 1000) -> Dict[str, Any]:
    """Inspect what Misata would generate from a story — without generating any rows.

    Returns the detected domain, confidence, near-misses, locale, scale,
    and a preview of the tables that would be produced. ``interpretation``
    lists every claim the sentence makes and which ones the parse could not
    apply (``not_honored``, each with its reason). Use this to confirm
    interpretation before committing to a (potentially large) generation.

    Args:
        story: Plain-English description of the dataset.
        rows:  Default row count for the primary table (affects preview only).
    """
    try:
        parser = StoryParser()
        parser.parse(story, default_rows=rows)
        report = parser.detection_report()
        return {
            "ok": True,
            "domain": report.domain,
            "domain_confidence": report.domain_confidence,
            "matched_keywords": report.matched_keywords,
            "near_misses": report.near_misses,
            "locale": report.locale,
            "scale": report.scale_params,
            "events": report.temporal_events,
            "tables": report.table_preview,
            "total_rows": report.total_rows,
            "warnings": report.warnings,
            "summary": report.summary(),
            "interpretation": parser.interpretation().to_dict(),
        }
    except Exception as exc:  # noqa: BLE001 - a tool returns every failure as a structured error
        return _tool_error(
            exc,
            "Check that the story is a non-empty string. "
            "Try calling list_domains() first to see which domain keywords are supported.",
        )


# Returns the tables, columns and relationships a story implies.
@mcp.tool(
    title="Inspect the schema behind a story",
    annotations=ToolAnnotations(
        title="Inspect the schema behind a story",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=True,
    ),
)
def inspect_schema(story: str, rows: int = 1000) -> Dict[str, Any]:
    """Return the full schema (tables, columns, relationships) for a story without
    generating data.

    Heavier than ``preview_story`` — includes every column with its type and
    distribution params. Use when the user wants to see the structure they'll
    get, or to author a ``misata.yaml`` file from a natural-language seed.

    Args:
        story: Plain-English description of the dataset.
        rows:  Default row count for the primary table.
    """
    try:
        schema = misata.parse(story, rows=rows)
    except Exception as exc:  # noqa: BLE001 - a tool returns every failure as a structured error
        return _tool_error(
            exc,
            "Try preview_story() first to see how Misata interprets your description. "
            "Adding a domain keyword (e.g. 'saas', 'fintech', 'ecommerce') often resolves parsing issues.",
        )

    tables_out = []
    for tbl in schema.tables:
        cols = schema.get_columns(tbl.name)
        tables_out.append({
            "name": tbl.name,
            "row_count": tbl.row_count,
            "description": tbl.description,
            "columns": [
                {
                    "name": c.name,
                    "type": c.type,
                    "unique": c.unique,
                    "nullable": c.nullable,
                    "params": dict(c.distribution_params or {}),
                }
                for c in cols
            ],
        })

    relationships_out = [
        {
            "parent_table": r.parent_table,
            "parent_key": r.parent_key,
            "child_table": r.child_table,
            "child_key": r.child_key,
        }
        for r in schema.relationships
    ]

    outcome_curves_out = [
        {
            "table": c.table,
            "column": c.column,
            "time_column": c.time_column,
            "time_unit": c.time_unit,
            "pattern_type": c.pattern_type,
            "value_mode": c.value_mode,
            "curve_points": c.curve_points,
        }
        for c in schema.outcome_curves
    ]

    return {
        "ok": True,
        "name": schema.name,
        "domain": schema.domain,
        "tables": tables_out,
        "relationships": relationships_out,
        "outcome_curves": outcome_curves_out,
        "summary": schema.summary(),
    }


# Generates data in memory and returns it. Writes to no database.
@mcp.tool(
    title="Generate a dataset from a sentence",
    annotations=ToolAnnotations(
        title="Generate a dataset from a sentence",
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=True,
    ),
)
def generate_dataset(
    story: str,
    rows: int = 1000,
    seed: Optional[int] = None,
    output_dir: Optional[str] = None,
    sample_rows: int = 5,
) -> Dict[str, Any]:
    """Generate a synthetic dataset from a story and write it to disk as CSV files.

    Returns the output directory, file paths, row counts per table, and a
    small sample of rows for each table so the agent can show the user what
    was produced without loading every row into context.
    ``interpretation`` reports each claim of the sentence as measured from the
    generated rows; check it for ``not_honored`` claims before reporting success.

    Args:
        story:        Plain-English description of the dataset.
        rows:         Default row count for the primary table.
        seed:         Optional random seed (same seed → byte-identical output).
        output_dir:   Where to write CSVs. Defaults to a fresh temp dir.
        sample_rows:  Number of rows from each table to include in the response (max 50).
    """
    sample_rows = max(0, min(sample_rows, 50))

    try:
        out_path = _output_dir(output_dir)
    except OSError as exc:
        return _tool_error(exc, _OUTPUT_DIR_HINT)

    try:
        tables = misata.generate(story, rows=rows, seed=seed)
    except Exception as exc:  # noqa: BLE001 - a tool returns every failure as a structured error
        return _tool_error(
            exc,
            "Try preview_story() first to verify Misata understands the story. "
            "If rows is very large (>1 000 000), reduce it. "
            "Adding a domain keyword such as 'saas', 'fintech', or 'ecommerce' "
            "ensures a richer, more reliable schema.",
        )

    files: List[Dict[str, Any]] = []
    for name, df in tables.items():
        csv_path = out_path / f"{name}.csv"
        df.to_csv(csv_path, index=False)
        files.append({
            "table": name,
            "path": str(csv_path),
            "rows": len(df),
            "columns": list(df.columns),
            "sample": _df_preview(df, sample_rows) if sample_rows else [],
        })

    total_rows = sum(f["rows"] for f in files)

    return {
        "ok": True,
        "output_dir": str(out_path),
        "files": files,
        "total_rows": total_rows,
        "table_count": len(files),
        "seed": seed,
        "coherence": _coherence_block(tables),
        "interpretation": tables.report.to_dict(),
    }


# Generates data from an explicit schema. Writes to no database.
@mcp.tool(
    title="Generate a dataset from a schema",
    annotations=ToolAnnotations(
        title="Generate a dataset from a schema",
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
def generate_from_schema(
    schema: Dict[str, Any],
    rows: int = 1000,
    seed: Optional[int] = 42,
    output_dir: Optional[str] = None,
    sample_rows: int = 5,
) -> Dict[str, Any]:
    """Generate a dataset from a schema you design. This is the primary Misata tool.

    DIVISION OF LABOUR
    You (the agent) design what the data should look like — the tables,
    columns, business rules, and declared targets. Misata handles the hard
    guarantees: every FK resolves, every rollup reconciles to the cent, every
    declared outcome curve is hit exactly, every seed produces byte-identical
    output. The response includes a per-relationship integrity proof.

    SCHEMA FORMAT  {table_name: {column_name: spec, ...}, ...}

    TABLE-LEVEL KEYS (inside a table dict)
      "__rows__": 5000          Per-table row count; overrides the global rows arg.
                                Always set this — one global count rarely fits all tables.
      "__constraints__"         List of row-level business rules (see CONSTRAINTS below).
      "__correlations__"        List of pairwise Pearson targets (see CORRELATIONS below).
      "__state_machine__"       Markov terminal-state assignment (see STATE MACHINE below).

    COLUMN TYPES
      integer, float, decimal   Numeric.
      string                    Short categorical or free text.
      text                      Long free text (descriptions, notes).
      email, phone, url, uuid   Semantic strings; always valid format.
      date, datetime            Temporal; realistic granularity applied automatically.
      boolean                   True/False with declared probability.
      object (json)             Nested object: {"type": "object", "fields": {"email": "email",
                                "age": {"type": "integer", "min": 18}, "tags": {"type": "list",
                                "items": "string"}}}. Optional: "optional": [...], "optional_rate".
      list (array)              {"type": "list", "items": <spec>, "min_items": 0, "max_items": 5,
                                "unique_items": true, "sorted": true}. Values are JSON text.

    COLUMN SPEC KEYS (inside a column dict)
      primary_key: true         Auto-incremented PK; column excluded from CSV output.
      foreign_key: {table, column}  Child FK; referential integrity guaranteed + verified.
      min / max                 Numeric or date bounds.
      decimals: 2               Decimal places for float output.
      unique: true              All values in the column are distinct.
      nullable: true            Allow nulls (default true).
      enum: [...]               Categorical choices. Add probabilities: [...] for weights;
                                omit for realistic Zipf-shaped rank frequencies.
      probabilities: [...]      Weights for enum choices; must sum to 1.0.

    DISTRIBUTIONS  (float / integer columns)
      distribution: normal      Also: lognormal, uniform, exponential, gamma
                                (shape, scale), beta (a, b), poisson (lambda),
                                binomial (n, p), power_law (alpha).
      mean / std                Normal params. Can be a scalar OR a per-row
                                parent-entity lookup:
                                  mean: {formula: "@patients.hba1c_baseline"}
                                The FK is resolved per-row so each child row's
                                distribution is anchored to its parent's value.
                                Use this for longitudinal data where within-entity
                                variation should be modelled separately from
                                between-entity variation.
      mu / sigma                Lognormal params (mu and sigma are of log(x)).
      min / max                 Hard clamps applied after sampling.
      Use lognormal for money, file sizes, session durations — anything
      right-skewed and strictly positive. Use normal for measurements.

    DERIVED COLUMNS
      formula: "quantity * unit_price"       Row-level arithmetic; pandas eval syntax.
      formula: "hours * @employees.rate"     Cross-table via FK: @parent_table.column.
      rollup: {from_table, fk, agg, column}  Parent column that EXACTLY reconciles with
                                              child rows under JOIN. agg: sum/count/mean/
                                              max/min. Add where: {col: val} to filter.
      RULE: use rollup (not formula) for any parent column that summarises child rows.
      Rollups are closed-form exact; formulas cannot cross the FK boundary correctly.

    CODE-STYLE STRINGS
      pattern: "SKU-\\d{5}"              Single pattern expanded per row.
      pattern: ["A/\\d{5}", "\\d{6}"]   List: one shape drawn per row.
      pattern_weights: [0.7, 0.3]        Weights for pattern list (optional).
      Supported tokens: \\d (digit), [A-Z] (uppercase letter), [a-z] (lowercase),
      literal chars, {n} repeat count. Example: "[A-Z]{2}-\\d{4}" → "AB-3721".

    TEXT SEMANTICS
      text_type: person_name    Always beats column-name inference. Options:
                                person_name, email, company, city, country,
                                postal_code, phone, url, description, username,
                                product_name, review_text, address, job_title.
      Dates: appointment times snap to 15-min business-hours grids; signups
      follow waking-hour rhythms; machine events keep sub-second precision.
      Names, genders, and emails are generated jointly and always agree.

    STRATIFIED DISTRIBUTIONS (profiles)
      Use when different subgroups need different distributions for the same column.
      profiles: [
        {when: "arm == 'placebo'",  distribution: normal, mean: -0.35, std: 0.50},
        {when: "arm == 'high_dose'", distribution: normal, mean: -1.25, std: 0.55},
      ]
      Rows that match no profile get the column's top-level distribution.
      The when expression is a pandas eval string; reference any already-generated
      column in the same table. Always list profiles after the columns they reference.

    INFORMATIVE MISSINGNESS (MAR)
      null_when: "dropout == False"        Null this column when expression is true.
      missing_if:                          Missing-At-Random tied to a predictor column.
        predictor: hba1c_baseline
        relationship: higher_increases_probability   # or lower_increases_probability
        base_rate: 0.05                    # null probability at predictor median
        max_rate: 0.40                     # null probability at predictor extreme
      Use null_when for status-conditional nulls (dropout_visit is null when not dropped
      out). Use missing_if when missingness is correlated with an observed variable.

    EXACT INCIDENCE CONTROL
      exact_incidence:                     Hit the declared count exactly (not approximately).
        mode: exact
        rate: 0.22                         # exactly floor(n * 0.22) rows become True
        group_by: arm                      # optional: apply per group
        rates: {placebo: 0.15, high_dose: 0.55}  # per-group exact rates
      Use exact_incidence instead of probability on boolean columns when the user states
      a precise rate that must hold in the data, not just on average.

    WITHIN-ENTITY TIME SERIES (longitudinal autocorrelation)
      time_series:                         Re-writes a column to have AR1 autocorrelation
        entity_id: patient_id              within each entity group.
        order_by: visit_number
        model: AR1                         # AR1 | linear_trend | random_walk | mean_reversion
        phi: 0.72                          # autocorrelation coefficient (AR1 only)
        noise_std: 0.30
        anchor_column: hba1c_baseline      # starting value (column in the same table)
        trend:
          slope_mean: -0.08               # mean drift per step
          slope_std: 0.02                 # per-entity slope variability
      Required for any longitudinal dataset (clinical visits, IoT sensors, user sessions).
      Without it every row is independent and the data fails any time-series test.

    CONSTRAINTS  (table-level __constraints__ list)
      {"type": "inequality", "column_a": "visit_date", "operator": ">=",
       "column_b": "enroll_date", "action": "cap"}
         Enforces column_a OP column_b. action: "cap" (snap column_a to column_b)
         or "drop" (remove violating rows). Works on dates and numerics.
      {"type": "col_range", "low_column": "min_price", "column": "price",
       "high_column": "max_price", "action": "cap"}
         Keeps low_column <= column <= high_column.
      {"type": "max_per_group", "group_by": "user_id", "max_count": 3}
         Limits rows per group value.
      {"type": "unique_combination", "columns": ["user_id", "product_id"]}
         No duplicate (col_a, col_b) pairs.
      Use constraints for any business rule that must hold on every row:
      visit_date >= enrollment_date, price > cost, resolution_day > onset_day.

    CORRELATIONS  (table-level __correlations__ list)
      [{"col_a": "bmi", "col_b": "systolic_bp", "r": 0.41}]
      Enforced via Iman-Conover (rank reordering): preserves each column's
      marginal distribution while hitting the declared Pearson r exactly.
      Declare correlations for any pair of measurements that co-vary in the
      real domain (bmi/bp, income/spending, tenure/salary).
      Also supports full matrix syntax:
        __correlations__:
          matrix:
            columns: [hba1c, glucose, bmi]
            values:
              hba1c:   [1.00, 0.65, 0.28]
              glucose: [0.65, 1.00, 0.22]
              bmi:     [0.28, 0.22, 1.00]

    ICC CLUSTER EFFECTS  (parent table __cluster_effect__)
      __cluster_effect__:
        affects_table: visits
        affects_columns:
          hba1c:
            icc: 0.18          # intraclass correlation coefficient
            sd_total: 1.5      # total standard deviation; sd_between = sqrt(icc)*sd_total
          systolic_bp:
            sd_between: 8.0    # supply sd_between directly if preferred
      Applies per-parent-entity random intercepts to the named child columns.
      Required for multi-site or multi-centre designs — without it all sites
      look identical and any ICC statistical test will detect the synthetic origin.
      icc: 0.10-0.30 is typical for clinical measurements across sites.

    STATE MACHINE  (table-level __state_machine__)
      __state_machine__:
        state_column: patient_status
        initial_state: enrolled
        transitions:
          enrolled: {on_treatment: 0.97, screen_failure: 0.03}
          on_treatment: {completed: 0.77, dropout: 0.23}
      Assigns one terminal state to every row by following the Markov chain.
      States with no outgoing transitions are terminal. Use for any process
      with defined states: clinical trial statuses, customer lifecycle,
      order fulfilment stages, support ticket resolution.

    SCHEMA-LEVEL DIRECTIVES  (top-level keys, siblings of the tables)

    __outcome_curves__  Declare aggregate targets the engine hits EXACTLY.
      [{"table": "orders", "column": "amount", "time_column": "order_date",
        "time_unit": "month", "value_mode": "absolute",
        "start_date": "2024-01-01", "avg_transaction_value": 120.0,
        "curve_points": [
          {"month": 1, "target_value": 50000.0},
          {"month": 6, "target_value": 110000.0},
          {"month": 12, "target_value": 200000.0}
        ]}]
      ALWAYS use this when the user states what a number should sum to per
      period: "revenue grows from $50k to $200k", "Q4 spike", "10x growth".
      avg_transaction_value drives row count per period; set it to roughly
      the median row value for that column.

    __rate_curves__  Per-period rate targets for boolean/categorical columns.
      [{"table": "transactions", "column": "is_fraud",
        "time_column": "transaction_date",
        "rate_points": [
          {"period": "2024-01", "rate": 0.02},
          {"period": "2024-Q4", "rate": 0.05}
        ]}]
      Use when fraud rate, churn rate, or conversion rate changes over time.

    __group_shares__  Exact shares of a measure across a categorical column.
      [{"table": "orders", "measure": "amount", "group_column": "plan",
        "shares": {"Starter": 0.2, "Pro": 0.5, "Enterprise": 0.3}}]
      The measure sums to those proportions per group, exactly. Paired with an
      __outcome_curves__ on the same table+measure, the split holds inside
      every declared period. Use for any "A is 40% of revenue, B is 35%..."
      statement.

    __waterfalls__  Movements that reconcile to declared running balances.
      [{"table": "mrr_movements", "starting_value": 100000,
        "points": [{"period": "2026-01", "ending_value": 106000}, ...],
        "inflow_shares": {"new": 0.7, "expansion": 0.3},
        "outflow_shares": {"churn": 1.0}}]
      Use for MRR bridges, cash-flow statements, any "opening + inflows -
      outflows = closing" ledger that has to tie out.

    __stock_flows__  Per-unit inventory identity: closing = opening + received
      - shipped, enforced for every SKU across every period. Use for warehouse
      / inventory data where stock levels must be internally consistent. Add
      "opening": {"flour": 120, ...} to fix each SKU's first opening level,
      e.g. to continue from a previous run's closing stock.
      With "sources" (and "period_unit") instead of "periods", the ledger is
      posted from other tables' rows per entity and day or month, an
      "entity" table carries each opening and final balance, and an optional
      "fee" posts where an eligible debit takes the running balance below a
      floor (overdraft fees that land in the same day's balance).

    __no_overlap__  An entity is in one place at a time: its [start, end)
      intervals never overlap.
      [{"table": "visits", "key": "resident_id", "start": "arrived_at",
        "end": "left_at"}]

    __capacity__  A resource never holds more concurrent intervals than its
      capacity (a constant "capacity", or "capacity_column" on its table).
      [{"table": "visits", "resource": "place_id", "start": "arrived_at",
        "end": "left_at", "capacity_column": "seats"}]
      A relationship's "parent_end" keeps a child inside its parent's span:
      {"parent": "visits.visit_id", "child": "orders.visit_id",
       "parent_time": "arrived_at", "parent_end": "left_at",
       "child_time": "ordered_at"}

    __lifecycles__  A state machine with *legal* transitions (stricter than a
      table-level __state_machine__: illegal jumps are impossible, not just
      unlikely).
      [{"name": "order_flow", "table": "orders", "state_column": "status",
        "start_column": "placed_at", "initial": "placed",
        "states": [{"name": "placed"}, {"name": "paid"}, {"name": "shipped"},
                   {"name": "delivered"}, {"name": "refunded", "terminal": true}],
        "transitions": [["placed","paid"],["paid","shipped"],
                        ["shipped","delivered"],["delivered","refunded"]]}]

    __missingness__  Why a value is missing, conditionally (schema-level MNAR).
      [{"table": "contacts", "column": "notes", "rate": 0.75, "else_rate": 0.05,
        "when_column": "is_active", "when_op": "==", "when_value": false}]
      The null rate is exact per branch. Use when missingness itself carries
      signal a cleaning step should be tested against.

    __processes__  How each case moves through steps over time, written out
      as an event-log table (one row per event: case key, step, activity,
      timestamp). Use for support tickets, claims, onboarding funnels, order
      fulfilment, anything where the user wants an event log, a process-mining
      dataset, rework loops or realistic step durations.
      [{"name": "ticket_flow", "cases_table": "tickets", "case_key": "ticket_id",
        "start_column": "opened_at", "initial": "opened",
        "transitions": {"opened": {"triaged": 1.0},
                        "triaged": {"resolved": 0.85, "escalated": 0.15},
                        "escalated": {"resolved": 1.0},
                        "resolved": {"closed": 0.9, "reopened": 0.1},
                        "reopened": {"triaged": 1.0}},
        "dwell": {"opened": {"distribution": "lognormal", "mu": 0, "sigma": 0.8,
                             "unit": "hours"}},
        "final_state_column": "status"}]
      A state with no transitions row is terminal. Each row sums to 1. The
      event table is named "<name>_events". Structure is exact and audited;
      path shares and durations are drawn from the declaration.

    DIRTY DATA ON PURPOSE  (exact counts, so a test has a known number to find)
      __duplicates__  [{"table": "contacts", "count": 60}]
      __typos__       [{"table": "contacts", "column": "city", "count": 120}]
      __outliers__    [{"table": "orders", "column": "amount", "count": 40}]
      Each injects exactly that many defects, leaving primary/unique/foreign
      keys intact. Use when the user is building or testing a data-quality or
      cleaning pipeline.

    __preset__  Use-case defaults: "demo" (dates up to the reference day, clean),
      "test" (<=200 rows, fixed seed), "load" (x10 rows), "ml" (declared
      nulls/outliers/typos/duplicates, keys protected), "eval" (demo dates, modest
      dirt). Declarations always win.

    __domain__  Domain hint for post-generation validation.
      "__domain__": "clinical_trial"   # or "clinical", "financial", "fintech"
      When set, generate_from_schema runs domain validation automatically and
      returns it as `domain_validation` in the response — no second call
      needed. Built-in ranges: HbA1c 4-14 %, BMI 10-80, systolic BP 60-260,
      age 0-130, glucose 2-40, cholesterol 1-20, hemoglobin 3-25 for clinical;
      price >= 0, discount 0-1, rate -1 to 100 for financial.

    There are ~24 schema-level declarations in total. The ones above cover the
    common cases; for the rest (retention cohorts, DAG edges, closure tables,
    graph motifs, time grids, bitemporal history) fetch
    https://misata.studio/docs/reference/declarations.md and check the exact
    key before inventing one.


    DESIGN RULES — follow these to get the best result in one pass

    1. Always set __rows__ per table. A fintech schema with customers=2000,
       accounts=4000, transactions=50000 is far better than 1000 everywhere.

    2. Every child table needs a FK column pointing to its parent PK. Without
       it orphan rows are generated and the integrity proof will fail.

    3. Use lognormal for money, file sizes, response times (right-skewed,
       strictly positive). Use normal for measurements (height, score, temp).

    4. Declare correlations for any pair that co-varies in the real domain.
       Generated data with an identity correlation matrix is the clearest
       synthetic-data tell there is.

    5. Use exact_incidence instead of probability when the user states a
       precise rate. "3% fraud" with probability: 0.03 gives ~3% on average;
       exact_incidence gives exactly 3%.

    6. Use rollup (not formula) for any parent column that must reconcile with
       child rows. customers.total_spent generated independently of orders will
       never match; a rollup makes it exact.

    7. Use __outcome_curves__ any time the user mentions a revenue shape, a
       growth trajectory, a seasonal pattern, or a specific period total. It
       is the single feature most likely to be forgotten and most visible when
       absent.

    8. Use profiles when two groups need different distributions. A clinical
       trial where all arms share one HbA1c distribution is statistically wrong
       and the difference will be caught by any summary table.

    9. For longitudinal data (visits, sessions, sensor readings), add
       time_series to the key measurement columns. Independent rows fail every
       autocorrelation test and are visually obvious when plotted.

    10. Add __state_machine__ to any entity that moves through a process. An
        order table with no status progression is not realistic order data.
        When the user wants the steps themselves (an event log, durations,
        loops), declare __processes__ instead.

    11. Typos are errors. An unknown distribution name or a misspelled
        parameter (lamda, mena) is rejected with a "did you mean" suggestion.
        Read the error and fix the key rather than dropping the parameter.

    12. After generating, call check_realism on the output_dir and fix what it
        flags: uniform money, every customer with the same number of orders,
        flat hour or weekday profiles, emails unrelated to names, no nulls.

    Args:
        schema:      Dict of table defs plus optional schema-level directives.
        rows:        Default row count for tables without __rows__.
        seed:        Random seed (same seed → byte-identical output on any machine).
        output_dir:  Where to write CSVs. Omit to use a fresh temp dir.
        sample_rows: Rows per table to include in the JSON response (max 50).
    """
    sample_rows = max(0, min(sample_rows, 50))

    try:
        out_path = _output_dir(output_dir)
    except OSError as exc:
        return _tool_error(exc, _OUTPUT_DIR_HINT)

    try:
        config = from_dict_schema(schema, row_count=rows, seed=seed)
        tables = misata.generate_from_schema(config)
    except Exception as exc:  # noqa: BLE001 - a tool returns every failure as a structured error
        return _tool_error(
            exc,
            "Check the schema dict format in this tool's description: each table maps "
            "column names to specs like {\"type\": \"integer\", \"primary_key\": true} or "
            "{\"type\": \"float\", \"min\": 1, \"max\": 100}. Foreign keys are "
            "{\"foreign_key\": {\"table\": \"users\", \"column\": \"id\"}}.",
        )

    files: List[Dict[str, Any]] = []
    for name, df in tables.items():
        csv_path = out_path / f"{name}.csv"
        df.to_csv(csv_path, index=False)
        files.append({
            "table": name,
            "path": str(csv_path),
            "rows": len(df),
            "columns": list(df.columns),
            "sample": _df_preview(df, sample_rows) if sample_rows else [],
        })

    # Integrity verification: prove every declared relationship holds, so the
    # agent can report "verified" instead of "should be fine".
    #
    # This was a hand-rolled copy of the rule, and it said
    # `all(...) if verification else True`. A single-table schema, or one whose
    # relationships did not resolve, came back "verified" having checked
    # nothing, and an agent relaying that to a user has no way to see the
    # difference. The library already ships the correct verifier, where an
    # empty result is a refusal rather than a pass, so use that one.
    from misata.compat import verify_integrity

    _report = verify_integrity(tables, config)
    verification: List[Dict[str, Any]] = [
        {"relationship": r["relationship"], "intact": r["intact"],
         "orphans": r["orphans"]}
        for r in _report.relationships
    ]
    _declared = len(config.relationships)
    _skipped = [r["relationship"] for r in _report.relationships
                if r.get("orphans", 0) < 0]
    if _declared == 0:
        _status = "nothing_to_verify"
    elif _skipped:
        _status = "incomplete"
    elif all(v["intact"] for v in verification):
        _status = "verified"
    else:
        _status = "failed"

    result = {
        "ok": True,
        "output_dir": str(out_path),
        "files": files,
        "total_rows": sum(f["rows"] for f in files),
        "table_count": len(files),
        "seed": seed,
        "integrity": {
            "verified": _status == "verified",
            # The distinction a boolean cannot carry. An agent telling a user
            # "verified" should be able to tell "checked and clean" apart from
            # "there was nothing to check".
            "status": _status,
            "declared": _declared,
            "checked": len(verification),
            "relationships": verification,
            "skipped": _skipped,
        },
        # FK integrity says the joins hold; coherence says the rows don't
        # contradict each other in ways a reader would catch (dates that run
        # backwards, totals that don't add up, a column that's 98% one value).
        # An agent should read the score and, if it's low, add realism
        # structure to the schema rather than accept the data.
        "coherence": _coherence_block(tables, schema=config),
    }
    _declared_domain = schema.get("__domain__") if isinstance(schema, dict) else None
    if _declared_domain:
        result["domain_validation"] = _domain_block(tables, str(_declared_domain))
    return result


# WRITES to the database you point it at, and can be asked to truncate existing tables. Plans by default and only applies when explicitly told to.
@mcp.tool(
    title="Seed a real database",
    annotations=ToolAnnotations(
        title="Seed a real database",
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=False,
        openWorldHint=True,
    ),
)
def seed_database(
    db_url: str,
    rows: int = 500,
    apply: bool = False,
    truncate: bool = False,
    append: bool = False,
    tables: Optional[List[str]] = None,
    skip_tables: Optional[List[str]] = None,
    seed: int = 42,
    allow_untranslated: bool = False,
) -> Dict[str, Any]:
    """Fill a live Postgres, SQLite or DuckDB database with realistic, connected data,
    read from the database's own schema.

    Reads the tables, columns, and foreign keys directly from the target
    database, generates data that respects them, inserts parents before
    children, then queries the database back to confirm every foreign key
    resolves. No schema file and no ORM are needed: a connection string is
    enough.

    SAFETY — this is the only Misata tool that writes to a user's database:
      * It **plans by default**. With ``apply=False`` (the default) nothing is
        written; you get the table list, insert order, existing row counts,
        and what would be inserted. Show that plan to the user.
      * Only call again with ``apply=True`` after the user has seen the plan
        and agreed. Never pass ``apply=True`` on a first call.
      * If any target table already has rows, the write is refused unless the
        user chooses ``truncate=True`` (wipe and reseed) or ``append=True``
        (keep existing rows, seed only empty tables, and draw foreign keys
        from the rows already there). Never guess between these.
      * ``truncate=True`` DESTROYS existing data. Only use it on a throwaway
        development database and only when the user explicitly asks.

    Args:
        db_url: Connection string, e.g. ``postgresql://localhost/myapp_dev``,
            ``sqlite:///dev.db`` or ``duckdb:///dev.duckdb``.
        rows: Base row count; reference and transaction tables scale from it.
        apply: False (default) plans only. True performs the write.
        truncate: Wipe target tables (children first) before seeding.
        append: Keep populated tables and seed only the empty ones.
        tables: Optional allow-list of table names to seed.
        skip_tables: Tables to leave untouched (migrations, auth, etc.).
        seed: Random seed; the same seed reproduces the same data.
        allow_untranslated: Seed tables whose CHECK or key the plan lists under
            ``untranslated``. The database still checks every row, and a
            violation writes nothing. Only with the user's agreement.

    Returns:
        A plan (``applied: false``) or a result with per-table row counts and
        a per-relationship integrity proof (``integrity.verified``).
    """
    try:
        from misata.db import (
            seed_database as _seed_db,
            table_row_counts,
            verify_referential_integrity,
            _topological_sort,
        )
        from misata.introspect import schema_from_db
    except ImportError as exc:
        return _tool_error(
            exc, 'Install database support with: pip install "misata[db]"'
        )

    if truncate and append:
        return {
            "ok": False,
            "error": "ConflictingOptions",
            "message": "truncate and append are mutually exclusive.",
            "suggestion": "Pick one: truncate wipes and reseeds, append keeps existing rows.",
        }

    try:
        config = schema_from_db(db_url, default_rows=rows, include_tables=tables)
    except Exception as exc:  # noqa: BLE001 - a tool returns every failure as a structured error
        return _tool_error(
            exc,
            "Check the connection string and that the database is reachable. "
            'Postgres needs: pip install "misata[db]"',
        )

    if not config.tables:
        return {"ok": False, "error": "NoTables",
                "message": "No tables found in that database.",
                "suggestion": "Create the schema first (run your migrations), then seed."}

    if skip_tables:
        config, effective_skip = prune_config_for_skip(config, set(skip_tables))
        cascaded = sorted(effective_skip - set(skip_tables))
        if not config.tables:
            return {"ok": False, "error": "NothingToSeed",
                    "message": "Every table was excluded by skip_tables.",
                    "suggestion": "Skip fewer tables, or use append to reference existing rows."}
    else:
        cascaded = []

    order = _topological_sort(config)
    existing = table_row_counts(db_url, order)
    nonempty = [t for t in order if existing.get(t, 0) > 0]
    row_plan = {t.name: t.row_count for t in config.tables}

    plan = {
        "database": db_url.split("@")[-1],  # never echo credentials back
        "insert_order": order,
        "foreign_keys": len(config.relationships),
        "tables": [
            {
                "name": t,
                "existing_rows": existing.get(t, 0),
                "will_insert": ("keep" if (append and t in nonempty)
                                else row_plan.get(t, 0)),
            }
            for t in order
        ],
        "tables_with_existing_data": nonempty,
        "also_skipped_because_their_parent_was_skipped": cascaded,
        "untranslated": [{"table": i.table, "kind": i.kind, "expression": i.expression,
                          "reason": i.reason} for i in config.report.untranslated],
    }

    if not apply:
        plan.update({
            "ok": True,
            "applied": False,
            "note": (
                "Plan only, nothing was written. Show this to the user. To "
                "write, call again with apply=true"
                + (
                    f" plus either truncate=true (DESTROYS the {len(nonempty)} "
                    "table(s) that already have rows) or append=true (keeps them)."
                    if nonempty else "."
                )
            ),
        })
        return plan

    if nonempty and not (truncate or append):
        return {
            "ok": False,
            "error": "TablesNotEmpty",
            "message": f"These tables already contain data: {', '.join(nonempty)}.",
            "suggestion": (
                "Ask the user which they want: truncate=true wipes and reseeds "
                "them (destructive), append=true keeps them and seeds only the "
                "empty tables, or skip_tables leaves them alone."
            ),
            "plan": plan,
        }

    config.seed = seed
    try:
        report = _seed_db(
            config, db_url, create=False, truncate=truncate, append=append,
            smart_mode=False, use_llm=False, allow_untranslated=allow_untranslated,
        )
        integrity = verify_referential_integrity(config, db_url)
    except Exception as exc:  # noqa: BLE001 - a tool returns every failure as a structured error
        return _tool_error(
            exc,
            "The schema was read but the write failed. Check that the "
            "connection has INSERT permission and that column types are supported.",
        )

    return {
        "ok": True,
        "applied": True,
        "mode": "truncate" if truncate else ("append" if append else "fresh"),
        "total_rows": report.total_rows,
        "table_rows": report.table_rows,
        "duration_seconds": round(report.duration_seconds, 3),
        "insert_order": order,
        "integrity": {
            "verified": integrity.verified,
            "total_orphans": integrity.total_orphans,
            "relationships": [
                {"relationship": r.label, "orphans": r.orphans, "intact": r.intact}
                for r in integrity.relationships
            ],
        },
        "note": (
            "Every foreign key was checked against the database itself, not "
            "just in memory."
        ),
    }


# ---------------------------------------------------------------------------
# Instant Sandbox Oracle for AI Coding Agents
# ---------------------------------------------------------------------------

@mcp.tool(
    title="Create an instant sandbox database",
    annotations=ToolAnnotations(
        title="Create an instant sandbox database",
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
def create_sandbox(
    domain: Optional[str] = None,
    story: Optional[str] = None,
    schema: Optional[Dict[str, Any]] = None,
    rows: int = 100,
    seed: int = 42,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Create and seed a real, isolated SQLite sandbox database for testing.

    Perfect for AI coding agents: spins up a queryable database with realistic,
    referentially intact tables (0 orphan foreign keys) so you can test SQL
    queries, analytics logic, or application code immediately without touching
    a real database.

    Args:
        domain: Pre-built domain template ('saas', 'ecommerce', 'fintech', 'healthcare').
        story: Plain-English description (e.g. 'A restaurant with tables, bookings, and guests').
        schema: Explicit schema dict if you want exact column control.
        rows: Base row count (default: 100). Transactions scale proportionally.
        seed: Random seed for 100% reproducible results (default: 42).
        db_path: Target SQLite file path (default: '.misata/sandbox.db').

    Returns:
        Dictionary with db_url, db_path, table summaries, DDL, and sample verification queries.
    """
    from misata.sandbox import SandboxError, create_sandbox as _create

    try:
        target = confine(db_path) if db_path else confine(_DEFAULT_SANDBOX)
        box = _create(domain=domain, story=story, schema=schema, rows=rows,
                      seed=seed, path=target)
    except PathNotAllowedError as exc:
        return _tool_error(exc, f"Pick a db_path inside the workspace, or ask the user to "
                                f"extend {ROOTS_ENV_VAR}.")
    except SandboxError as exc:
        return _tool_error(exc, "Choose a new db_path, or adjust the schema, story or domain.")
    except Exception as exc:  # noqa: BLE001 - every failure returns an envelope, never a traceback
        return _tool_error(exc, "Failed to build the sandbox schema; check the schema or story.")

    return {
        "ok": True,
        "message": (f"Sandbox database created and seeded with {box.total_rows:,} rows "
                    f"across {len(box.tables)} tables."),
        "db_url": box.db_url,
        "db_path": str(box.path),
        "dialect": "sqlite",
        "tables": {name: {"rows": t.rows, "columns": list(t.columns)}
                   for name, t in box.tables.items()},
        "total_rows": box.total_rows,
        "integrity_verified": box.integrity_verified,
        "foreign_keys_count": box.foreign_keys,
        "ddl": box.ddl,
        "sample_queries": list(box.sample_queries),
        "how_to_query": ("Use the query_sandbox tool, or open the file with any SQLite "
                         f"client: {box.path}"),
    }


@mcp.tool(
    title="Query the sandbox database",
    annotations=ToolAnnotations(
        title="Query the sandbox database",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
def query_sandbox(
    query: str,
    db_path: Optional[str] = None,
    limit: int = 100,
) -> Dict[str, Any]:
    """Execute a read-only SQL query against the sandbox database.

    Allows AI coding agents to verify SQL queries, test aggregations, or inspect
    data in the sandbox directly without opening external terminals.

    Args:
        query: SQL SELECT query to execute.
        db_path: Optional path to the database (defaults to '.misata/sandbox.db').
        limit: Max rows to return (default: 100).

    Returns:
        Dict with columns, rows (as list of dicts), row_count, and execution status.
    """
    from misata.sandbox import SandboxError, query_sandbox as _query
    from misata.sqlutil import ReadOnlyViolation

    cleaned = query.strip().rstrip(";").strip()
    try:
        target = confine(db_path) if db_path else confine(_DEFAULT_SANDBOX)
        result = _query(cleaned, path=target, limit=max(1, min(limit, _MAX_ROWS)))
    except PathNotAllowedError as exc:
        return _tool_error(exc, f"Query a sandbox inside the workspace, or ask the user to "
                                f"extend {ROOTS_ENV_VAR}.")
    except FileNotFoundError as exc:
        return {"ok": False, "error": "FileNotFound",
                "message": f"{exc}. Call create_sandbox first."}
    except ReadOnlyViolation as exc:
        return {"ok": False, "error": "ReadOnlyViolation", "message": str(exc),
                "query": cleaned}
    except SandboxError as exc:
        return {"ok": False, "error": type(exc).__name__, "message": str(exc),
                "query": cleaned}
    return {
        "ok": True,
        "query": cleaned,
        "columns": list(result.columns),
        "rows": list(result.rows),
        "row_count": result.row_count,
        "truncated": result.truncated,
    }


# Checks a schema for infeasible declarations. Changes nothing.
@mcp.tool(
    title="Validate a misata.yaml",
    annotations=ToolAnnotations(
        title="Validate a misata.yaml",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
def validate_yaml(yaml_text: str) -> Dict[str, Any]:
    """Validate a ``misata.yaml`` document at two levels.

    Runs both checks in sequence:
      1. **Structural** — the published JSON Schema (correct field types,
         required fields, enum values). Catches typos and shape errors.
      2. **Semantic** — ``misata.experimental.validate_schema`` (probabilities sum to 1.0,
         every foreign_key has a matching Relationship, no cycles, outcome
         curves reference real columns, etc.). These are the rules that
         would crash generation; the error messages include suggested fixes.

    Use this when an agent has authored or edited a misata.yaml on the
    user's behalf and wants to confirm it parses *and* will actually
    generate before invoking ``generate_dataset``.

    Args:
        yaml_text: The full contents of a misata.yaml file as a string.

    Returns:
        ``{"valid": true}`` if both checks pass; otherwise
        ``{"valid": false, "errors": [...], "stage": "structural"|"semantic"}``
        with the layer that failed first.
    """
    try:
        import yaml
    except ImportError:
        return {"valid": False, "errors": ["PyYAML is not available in this environment"], "stage": "import"}

    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        return {
            "valid": False,
            "errors": [
                "jsonschema is not installed. Install with: pip install \"misata[mcp]\""
            ],
            "stage": "import",
        }

    # Stage 0 — YAML parse
    try:
        document = yaml.safe_load(yaml_text)
    except yaml.YAMLError as exc:
        return {"valid": False, "errors": [f"YAML parse error: {exc}"], "stage": "yaml"}

    if not isinstance(document, dict):
        return {
            "valid": False,
            "errors": ["Root of misata.yaml must be a mapping"],
            "stage": "yaml",
        }

    from misata.validation import validate_schema
    from misata.yaml_schema import json_schema as load_json_schema
    from misata.yaml_schema import load_yaml_schema

    # Stage 1 — structural (JSON Schema)
    json_schema = load_json_schema()
    structural = sorted(
        Draft202012Validator(json_schema).iter_errors(document),
        key=lambda e: list(e.absolute_path),
    )
    if structural:
        return {
            "valid": False,
            "stage": "structural",
            "errors": [
                {"path": list(e.absolute_path), "message": e.message}
                for e in structural[:25]
            ],
            "error_count": len(structural),
        }

    # Stage 2 — semantic (sum-to-1, FK integrity, cycles, …) via load + validate
    # Use a tempfile because load_yaml_schema reads from disk.
    try:
        with tempfile.NamedTemporaryFile(
            "w", suffix=".yaml", delete=False, encoding="utf-8"
        ) as fh:
            fh.write(yaml_text)
            tmp_path = Path(fh.name)
        schema = load_yaml_schema(tmp_path)
        validate_schema(schema)
    except misata.SchemaValidationError as exc:
        return {
            "valid": False,
            "stage": "semantic",
            "errors": [{"message": issue} for issue in exc.issues],
            "error_count": len(exc.issues),
        }
    except Exception as exc:  # noqa: BLE001 - any load error counts as semantic failure
        return {
            "valid": False,
            "stage": "semantic",
            "errors": [{"message": f"{type(exc).__name__}: {exc}"}],
            "error_count": 1,
        }
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass

    # Stage 3 — feasibility (declarations that parse, and contradict each
    # other). `generate_from_schema` refuses these, so a tool whose whole
    # question is "will this generate?" has to ask the same one. Shares summing
    # to 1.5 pass every check above: each is a well-formed float in a
    # well-formed mapping, and only their sum is impossible.
    try:
        from misata.feasibility import check_feasibility, InfeasibleSchema
    except ImportError:
        return {"ok": True, "valid": True, "errors": [], "stage": "ok"}

    try:
        check_feasibility(schema)
    except InfeasibleSchema as exc:
        # Each conflict carries its own arithmetic and a suggested fix. Pass
        # them through rather than collapsing to a message: showing the sum
        # that cannot hold is what lets the agent repair the schema itself
        # instead of guessing at what offended.
        return {
            "valid": False,
            "stage": "feasibility",
            "errors": [
                {
                    "kind": c.kind,
                    "where": c.where,
                    "declarations": c.declarations,
                    "arithmetic": c.arithmetic,
                    "remedy": c.remedy,
                }
                for c in exc.conflicts
            ],
            "error_count": len(exc.conflicts),
        }

    return {"ok": True, "valid": True, "errors": [], "stage": "ok"}


# Reads CSVs and scores them. Writes nothing.
@mcp.tool(
    title="Audit a dataset for reader-visible contradictions",
    annotations=ToolAnnotations(
        title="Audit a dataset for reader-visible contradictions",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=True,
    ),
)
def audit_dataset(dataset_dir: str, top_findings: int = 20) -> Dict[str, Any]:
    """Score a folder of CSVs for the contradictions a human reader would catch.

    This is Misata's coherence audit run on data that already exists — data
    an agent generated in an earlier step, data a user built by hand, or the
    output of some other tool. It checks, among other things:

      * timestamps that run backwards (shipped before ordered, resolved
        before opened),
      * derived columns that do not reconcile with their inputs
        (``total`` != ``quantity * unit_price``),
      * geographic fields that disagree (city / state / postcode / country),
      * near-constant columns (98% one value — a distribution tell),
      * filler text and out-of-scale numerics.

    A score of 100 is clean. Below ~85 usually means the *schema* is missing
    realism structure, not that individual rows need patching: add
    ``__correlations__``, ``profiles``, ``time_series``, a ``__state_machine__``,
    or an ``__outcome_curves__`` declaration and regenerate.

    Args:
        dataset_dir:   Directory containing one CSV per table (e.g. the
                       ``output_dir`` returned by ``generate_from_schema``).
        top_findings:  Max findings to include in the response (default 20).

    Returns:
        ``{"score": 0-100, "clean": bool, "counts": {...}, "findings": [...]}``.
    """
    try:
        tables = _load_csv_dir(dataset_dir)
    except Exception as exc:  # noqa: BLE001 - a tool returns every failure as a structured error
        return _tool_error(
            exc,
            "Point dataset_dir at a folder with one CSV per table. The "
            "output_dir from generate_from_schema or generate_dataset is "
            "exactly this shape.",
        )
    try:
        report = misata.coherence_audit(tables)
    except Exception as exc:  # noqa: BLE001 - a tool returns every failure as a structured error
        return _tool_error(exc, "The CSVs loaded but the audit failed — please report this.")

    d = report.to_dict()
    findings = d.get("findings") or []
    top_findings = max(0, min(top_findings, 200))
    return {
        "ok": True,
        "score": d.get("score"),
        "clean": d.get("clean"),
        "counts": d.get("counts"),
        "summary": report.summary(),
        "tables_audited": list(tables.keys()),
        "findings": findings[:top_findings],
        "findings_truncated": max(0, len(findings) - top_findings),
    }


# Reads a schema and reports what generating it would do. Generates nothing.
@mcp.tool(
    title="Explain what a schema will generate",
    annotations=ToolAnnotations(
        title="Explain what a schema will generate",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
def explain_schema(schema: Dict[str, Any], seed: Optional[int] = 42,
                   max_invariants: int = 50) -> Dict[str, Any]:
    """Show what generate_from_schema would do with a schema, without generating.

    Call it before ``generate_from_schema`` on a schema you designed: it is
    cheap, and it catches the mistakes that would otherwise surface after a
    long run. Returns each table's planned row count and approximate memory,
    the declarations and the columns each one writes, any column two
    declarations both write, every outcome curve's period plan and warnings,
    and the invariants ``attest_dataset`` will check on the output. When
    ``will_generate`` is false, ``conflicts`` names each contradiction with
    the arithmetic and a remedy; fix those in the schema and call again.

    Args:
        schema:         The schema dict you would pass to generate_from_schema.
        seed:           The seed you would generate with.
        max_invariants: How many invariants to include in the response.

    Returns:
        ``{"ok", "will_generate", "total_rows", "estimated_bytes", "tables",
        "relationships", "declarations", "writers", "overlaps", "conflicts",
        "conformance", "invariants", "invariants_total"}``.
    """
    from misata.explain import explain

    try:
        plan = explain(from_dict_schema(schema, seed=seed)).to_dict()
    except Exception as exc:  # noqa: BLE001 - a tool returns every failure as a structured error
        return _tool_error(exc, "Check the schema against generate_from_schema's "
                                "description; the error names the field.")
    invariants = plan.pop("invariants")
    limit = max(0, min(max_invariants, 1000))
    return {"ok": True, **plan, "invariants": invariants[:limit],
            "invariants_total": len(invariants)}


@mcp.tool(
    title="Solve outcome curves to hit a pipeline's targets",
    annotations=ToolAnnotations(
        title="Solve outcome curves to hit a pipeline's targets",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
def solve_outcome(schema: Dict[str, Any], queries: Dict[str, str],
                  targets: List[Dict[str, Any]], tolerance: str = "1%",
                  max_iterations: int = 15, seed: Optional[int] = 42) -> Dict[str, Any]:
    """Find outcome-curve values that make SQL metrics over the data hit targets.

    Use it when the number that matters is computed from the generated
    tables rather than declared on them: net revenue after refunds, revenue
    after a fee, a ratio of two tables. Each query runs in DuckDB over the
    generated tables and returns two columns, the period and the value, one
    row per period. Each target names a metric, the ``table.column`` outcome
    curve that moves it (the lever, which must have exact per-period
    values), and the value per period. Set ``direction: "inverse"`` when a
    larger lever lowers the metric, as refunds lower net revenue.

    Nothing is written. On success, replace each lever curve's
    ``curve_points`` in your schema with ``levers[lever]``, then generate as
    usual; ``attest_dataset`` will confirm the curves hold.

    Args:
        schema:         The schema dict, with an outcome curve per lever.
        queries:        Metric name to DuckDB query, e.g. ``{"net": "SELECT
                        date_trunc('month', ordered_at), SUM(amount) * 0.97
                        FROM orders GROUP BY 1"}``.
        targets:        ``[{"metric", "lever", "values": {"2025-01": 70000},
                        "direction"?}]``.
        tolerance:      Relative tolerance per period, e.g. ``"0.5%"``.
        max_iterations: Generate-and-query rounds allowed, at most 40.
        seed:           Seed used for every round.

    Returns:
        ``{"ok", "converged", "reason", "message", "iterations",
        "best_iteration", "levers", "steps"}``. ``reason`` is one of
        converged, max_iterations, max_seconds, diverging, unresponsive,
        infeasible, pipeline_error; ``message`` says what to change when it
        is not converged.
    """
    from misata.solve import SolveError, SQLRunner, solve

    try:
        runner = SQLRunner(queries, timeout=30.0, memory_limit="2GB")
        result = solve(from_dict_schema(schema, seed=seed), runner, targets,
                       tolerance=tolerance, max_iterations=max(1, min(max_iterations, 40)),
                       max_seconds=300.0)
    except SolveError as exc:
        return _tool_error(exc, "Each lever must be an outcome curve with exact values, and "
                                "each target's periods must fall inside that curve.")
    except Exception as exc:  # noqa: BLE001 - a tool returns every failure as a structured error
        return _tool_error(exc, "Check the schema with explain_schema first.")
    data = result.to_dict()
    return {"ok": result.converged, "converged": result.converged, "reason": result.reason,
            "message": result.message, "iterations": result.iterations,
            "best_iteration": result.best_iteration, "levers": data["levers"],
            "conflicts": data["conflicts"], "steps": data["steps"][-10:]}


# Reads the dataset and writes three attestation files beside it.
@mcp.tool(
    title="Attest a dataset against its schema",
    annotations=ToolAnnotations(
        title="Attest a dataset against its schema",
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
def attest_dataset(
    dataset_dir: str,
    schema: Dict[str, Any],
    seed: Optional[int] = 42,
    max_invariants: int = 50,
    require_exercised: bool = False,
) -> Dict[str, Any]:
    """Prove a written dataset holds what its schema declared, in a standard format.

    Recomputes every invariant the schema implies (outcome-curve totals, rate
    anchors, group shares, ledger identities, foreign keys, unique columns)
    with DuckDB against the files, and pins each file by SHA-256. Writes
    ``attestation.intoto.json`` (an in-toto v1 Statement that cosign and
    GitHub's actions/attest accept), ``attestation.dsse.json`` and
    ``verify.py`` into ``dataset_dir``. Anyone can rerun ``python verify.py``
    with only duckdb installed.

    Use it after ``generate_from_schema`` with the same schema and seed, and
    report ``result`` to the user: ``PASSED`` means every declared property
    holds in the files on disk. Domain rules the schema binds (and those its
    declarations imply) are certified by name and listed in ``rules``.

    Args:
        dataset_dir:    Folder with one ``<table>.csv`` or ``<table>.parquet``
                        per table (the ``output_dir`` of generate_from_schema).
        schema:         The same schema dict passed to generate_from_schema.
        seed:           The seed used to generate, recorded in the Statement.
        max_invariants: How many invariants to include in the response.
        require_exercised: Fail the certificate when a bound rule applies to
                        no row of the data, instead of only listing it.

    Returns:
        ``{"ok", "result", "invariants_held", "invariants_total", "failures",
        "subjects", "files", "invariants", "invariants_truncated", "rules",
        "rules_not_exercised"}``. Each entry of ``rules`` has ``id``, ``rule``,
        ``version``, ``title``, ``status`` (``passed``, ``failed`` or
        ``not_exercised``) and ``reason``; ``rules_not_exercised`` lists the
        ids of the rules that applied to no row
        (``rule.<rule>@<version>[<table>]``, ``#<n>`` on a repeat), as
        ``check_rules`` names them.
    """
    from misata.attestation import AttestationError, attest

    try:
        directory = confine(dataset_dir)
        config = from_dict_schema(schema, seed=seed)
        result = attest(directory, config, require_exercised=require_exercised)
    except PathNotAllowedError as exc:
        return _tool_error(exc, f"Pass a dataset_dir inside the allowed roots, or set "
                                f"{ROOTS_ENV_VAR}.")
    except AttestationError as exc:
        return _tool_error(exc, "Generate the dataset first, into this folder, from the "
                                "same schema.")
    except Exception as exc:  # noqa: BLE001 - a tool returns every failure as a structured error
        return _tool_error(exc, "Check that the schema is the one the dataset was generated "
                                "from.")

    invariants = result.invariants
    limit = max(0, min(max_invariants, 1000))
    return {
        "ok": True,
        "result": result.statement["predicate"]["result"],
        "invariants_held": len(invariants) - len(result.failures),
        "invariants_total": len(invariants),
        "failures": result.failures,
        "subjects": result.statement["subject"],
        "files": {k: str(v) for k, v in result.files.items()},
        "invariants": invariants[:limit],
        "invariants_truncated": max(0, len(invariants) - limit),
        "rules": result.rules,
        "rules_not_exercised": [rule["id"] for rule in result.not_exercised],
    }


# Reads the shipped rule packs. Writes nothing.
@mcp.tool(
    title="List the shipped domain rules",
    annotations=ToolAnnotations(
        title="List the shipped domain rules",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
def list_rules(pack: Optional[str] = None) -> Dict[str, Any]:
    """List the domain rules ``check_rules`` and ``__rules__`` can bind.

    Call it before writing a binding: it gives each rule's id, the roles a
    binding must fill and the params it may set.

    Args:
        pack: Only the rules of this shipped pack (``accounting``,
              ``banking``, ``insurance``, ...); all of them when omitted.

    Returns:
        ``{"ok", "rules"}``: one entry per rule with ``id``, ``version``,
        ``pack``, ``title``, ``roles`` (each with ``kind``: a ``column`` role
        adds ``type`` and its ``table`` role, a ``join`` role ``from`` and
        ``to``) and ``params`` (each with ``kind`` and ``default``). Bind a
        table role to a table name, a column role to a column name and a
        join role to ``{"keys": [[from_column, to_column]]}``.
    """
    from misata.rules import RuleError, rule_catalog

    try:
        return {"ok": True, "rules": rule_catalog(pack)}
    except RuleError as exc:
        return _tool_error(exc, "Omit pack to list every shipped rule.")


# Reads a dataset and runs rules over it. Writes nothing.
@mcp.tool(
    title="Check domain rules on a dataset",
    annotations=ToolAnnotations(
        title="Check domain rules on a dataset",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
def check_rules(
    dataset_dir: str,
    rules: List[Dict[str, Any]],
    require_exercised: bool = False,
    max_examples: int = 5,
) -> Dict[str, Any]:
    """Run named domain rules over any data folder, whoever wrote it.

    Reads CSV, JSON Lines or Parquet files (or ``data.duckdb``) in
    ``dataset_dir`` with DuckDB and reports, for each bound rule, how many
    rows break it out of the rows it applies to, with a few violating rows.
    Writes nothing. A binding naming a table or column the folder lacks is
    refused as an error naming what the folder holds. A rule that applies to
    no row is ``not_exercised``: listed, not failed, unless
    ``require_exercised``; ``passed`` is false when no rule applies to any
    row, as nothing was then checked.

    Args:
        dataset_dir:       Folder holding one file per table.
        rules:             Rule bindings, each ``{"rule": "<pack>.<name>",
                           "roles": {...}}`` with ``params`` and ``version``
                           optional. A role is a table or column name; a join
                           role is ``{"keys": [[from_column, to_column]]}``.
        require_exercised: Fail a rule that applies to no row.
        max_examples:      Violating rows to return for each failing rule.

    Returns:
        ``{"ok", "passed", "rules", "rules_not_exercised"}``: ``rules`` holds
        one outcome per binding (``id``, ``key``, ``rule``, ``version``,
        ``title``, ``status``, ``violations``, ``exercised``, ``reason``,
        ``examples``, ``sql``) and ``rules_not_exercised`` the ids of the
        unexercised ones, as ``attest_dataset`` names them
        (``rule.<rule>@<version>[<table>]``, ``#<n>`` on a repeat).
    """
    import duckdb

    from misata.attestation import AttestationError
    from misata.rules.check import check
    from misata.rules.model import RuleError

    try:
        directory = confine(dataset_dir)
        report = check(directory, rules, require_exercised=require_exercised,
                       examples=max(0, min(max_examples, 100)))
    except PathNotAllowedError as exc:
        return _tool_error(exc, f"Pass a dataset_dir inside the allowed roots, or set "
                                f"{ROOTS_ENV_VAR}.")
    except (RuleError, AttestationError, OSError, ValueError, duckdb.Error) as exc:
        return _tool_error(exc, "Call list_rules for each shipped rule's id, roles and "
                                "params; bind every join role with keys, and name tables "
                                "and columns the folder holds.")
    return {
        "ok": True,
        "passed": report.passed,
        "rules": [outcome.to_dict() for outcome in report.outcomes],
        "rules_not_exercised": [outcome.id for outcome in report.not_exercised],
    }


# Reads CSVs and scores their realism. Writes nothing.
@mcp.tool(
    title="Check a dataset for the tells of synthetic data",
    annotations=ToolAnnotations(
        title="Check a dataset for the tells of synthetic data",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=True,
    ),
)
def check_realism(dataset_dir: str, skip: Optional[List[str]] = None) -> Dict[str, Any]:
    """Find the statistical shapes that make a dataset look generated.

    Where ``audit_dataset`` finds contradictions, this finds shapes real data
    almost never has, with no real data to compare against: money spread
    evenly from min to max, every customer with about the same number of
    orders, perfectly balanced categories, flat weekday or hour-of-day
    profiles, timestamps piled up at midnight, placeholder values
    (@example.com, John Doe), emails unrelated to names, small name pools,
    templated or repetitive free text, prose with a tiny vocabulary, review
    text whose tone ignores its rating, descriptions unrelated to their
    titles, tables with no nulls at all. Works on data from any generator,
    including a script you wrote.

    Fix a finding in the schema, not the rows: lognormal for money, a curve or
    weights for time, ``sampling`` on foreign keys, ``null_rate`` or
    ``__missingness__`` for optional fields. Pass ``skip`` for tells that are
    intended (a randomised A/B split is balanced on purpose).

    Args:
        dataset_dir: Directory with one CSV per table (the ``output_dir`` from
            ``generate_from_schema``).
        skip: Check names to leave out, e.g. ``["too_clean"]``.

    Returns:
        ``{"score": 0-1, "passed": bool, "counts": {...}, "tells": [...]}``,
        each tell with its check, table, column, status and evidence.
    """
    try:
        tables = _load_csv_dir(dataset_dir)
    except Exception as exc:  # noqa: BLE001 - a tool returns every failure as a structured error
        return _tool_error(exc, "Point dataset_dir at a folder with one CSV per table.")
    try:
        report = misata.realism_report(tables, skip=skip or ())
    except ValueError as exc:
        return _tool_error(exc, "Use check names from the error message in skip.")
    d = report.to_dict()
    return {
        "ok": True,
        "score": d["score"],
        "passed": d["passed"],
        "counts": d["counts"],
        "summary": report.summary(),
        "tells": [c.to_dict() for c in report.tells],
    }


# Reads CSVs and checks value ranges. Writes nothing.
@mcp.tool(
    title="Validate a dataset against domain rules",
    annotations=ToolAnnotations(
        title="Validate a dataset against domain rules",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=True,
    ),
)
def validate_domain(dataset_dir: str, domain: str) -> Dict[str, Any]:
    """Flag values that are physiologically or financially impossible for a domain.

    Where ``audit_dataset`` checks internal consistency, this checks values
    against what the outside world allows. Built-in ranges include, for
    ``clinical`` / ``clinical_trial``: HbA1c 4-14%, BMI 10-80, systolic BP
    60-260, age 0-130, glucose 2-40, cholesterol 1-20, hemoglobin 3-25; for
    ``financial`` / ``fintech``: price >= 0, discount 0-1, rate -1 to 100.

    Use after generating a dataset in a regulated or measurement-heavy
    domain, or when the user asks "is this data plausible for a real
    clinic / bank?".

    Args:
        dataset_dir: Directory containing one CSV per table.
        domain:      One of ``clinical_trial``, ``clinical``, ``financial``,
                     ``fintech``.

    Returns:
        ``{"passed": bool, "errors": [...], "warnings": [...]}``. ``passed``
        is True when there are no ERROR-level findings.
    """
    if domain not in _VALIDATION_DOMAINS:
        # validate_domain does not raise on an unknown domain — it runs zero
        # checks and reports "all passed", which is a dangerous thing to hand
        # back to an agent that will relay it as reassurance.
        return {
            "ok": False,
            "error": "UnknownDomain",
            "message": f"{domain!r} has no built-in validation rules.",
            "suggestion": f"Use one of: {', '.join(sorted(_VALIDATION_DOMAINS))}.",
        }

    try:
        tables = _load_csv_dir(dataset_dir)
    except Exception as exc:  # noqa: BLE001 - a tool returns every failure as a structured error
        return _tool_error(
            exc,
            "Point dataset_dir at a folder with one CSV per table.",
        )
    from misata.validator import validate

    try:
        report = validate(tables, domain=domain)
    except Exception as exc:  # noqa: BLE001 - a tool returns every failure as a structured error
        return _tool_error(
            exc,
            "domain must be one of: clinical_trial, clinical, financial, fintech.",
        )
    d = report.to_dict() if hasattr(report, "to_dict") else {}
    return {
        "ok": True,
        "domain": domain,
        "passed": report.passed,
        "summary": report.summary(),
        "errors": d.get("errors", getattr(report, "errors", [])),
        "warnings": d.get("warnings", getattr(report, "warnings", [])),
        "tables_checked": list(tables.keys()),
    }


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    """Run the Misata MCP server over stdio.

    Invoked by the ``misata-mcp`` console script. Most users won't call this
    directly — they configure their MCP client (Claude Desktop, Cursor,
    Windsurf, etc.) to launch ``misata-mcp`` and the client manages the process.
    """
    # Report Misata's own version, not the `mcp` library's.
    #
    # FastMCP takes no version argument, so the low-level server fell back to
    # the library's and a client's handshake showed "misata 1.29.0", a release
    # of Misata that has never existed. Anyone reading it had no way to tell
    # which engine they were talking to, or to report a bug against the right
    # one. Guarded, because this is cosmetic and must never stop the server.
    try:
        from misata import __version__ as _engine_version
        mcp._mcp_server.version = _engine_version
    except Exception:  # noqa: BLE001 - the version label is cosmetic
        pass

    # FastMCP.run() handles signal management, transport setup, and request loop.
    mcp.run()


if __name__ == "__main__":  # pragma: no cover
    main()
