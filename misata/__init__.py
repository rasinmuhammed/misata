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
    from misata.experimental import LLMSchemaGenerator
    gen = LLMSchemaGenerator(provider="groq")
    tables = misata.generate_from_schema(gen.generate_from_story("A fintech fraud dataset"))
"""

__version__ = "0.9.8.1"
__author__ = "Muhammed Rasin"

import datetime as _datetime
import importlib
import importlib.util
import sys
import types
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple

from misata._tiers import EXPERIMENTAL, INTERNAL, NOT_AT_ROOT


# ---------------------------------------------------------------------------
# Top-level convenience functions
# ---------------------------------------------------------------------------

def parse(story: str, rows: int = 10_000, today: "_datetime.date | str | None" = None) -> "SchemaConfig":
    """Parse a plain-English story into a SchemaConfig.

    Uses the rule-based StoryParser — no API key required.

    Args:
        story: Plain-English description of the dataset.
        rows:  Default row count for the primary table.
        today: The reference date that relative windows ("over the last 18
               months", "since 2023") end on and every template date ends
               by: a date or an ISO ``YYYY-MM-DD`` string, 2024-12-31 when
               omitted.

    Returns:
        SchemaConfig ready for inspection or generation.

    Example::

        schema = misata.parse("A SaaS company with 5k users")
        print(schema.summary())
    """
    from misata.story_parser import StoryParser
    return StoryParser().parse(story, default_rows=rows, today=today)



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
    cascades, group shares, lifecycles, composite keys, a formula reading a
    roll-up's total) are still held, and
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
    from misata._shared import collect_batches
    from misata.simulator import DataSimulator

    sim = DataSimulator(schema, custom_generators=custom_generators, strict=strict)
    return collect_batches(sim.generate_all())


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
    today: "_datetime.date | str | None" = None,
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
        today:             The reference date: a relative window ("over the
                           last 18 months", "since 2023", "this year") ends on
                           it, and with no window every date ends by it. A
                           date or an ISO ``YYYY-MM-DD`` string; 2024-12-31
                           when omitted, so the same seed gives the same rows
                           on any calendar day.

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
    schema = parser.parse(story, default_rows=rows, today=today)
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
        verify:            If True, run :func:`misata.experimental.story_audit` on the result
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

    # A plain dict is the shape an LLM emits and the shape the MCP tool takes.
    # A SchemaConfig dump (tables as a list) is read as one; any other mapping
    # is a dict schema.
    if isinstance(schema, dict) and isinstance(schema.get("tables"), list):
        from misata.yaml_schema import schema_from_dump
        schema = schema_from_dump(schema)
    elif isinstance(schema, dict):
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
        from misata._shared import attach_capsule
        attach_capsule(schema, capsule)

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


# ---------------------------------------------------------------------------
# Public API, loaded on first use
# ---------------------------------------------------------------------------
#
# ``import misata`` binds the functions above and nothing else. Every other
# core name maps to the module that defines it and is imported the first time
# it is read (PEP 562), so a caller pays for pandas, scipy or the solver only
# when it touches something that needs them. The ``TYPE_CHECKING`` block
# repeats the table for type checkers and editors; tests/test_import_cost.py
# keeps the two in step.
#
# Names outside the core (see misata._tiers) still resolve here to the same
# objects, each emitting one MisataDeprecationWarning per process that says
# where the name lives now.


def _exports(module: str, *names: str) -> Dict[str, Tuple[str, str]]:
    return {name: (module, name) for name in names}


#: Core name -> (defining module, attribute of that module).
_LAZY: Dict[str, Tuple[str, str]] = {
    **_exports("misata.yaml_schema", "load_schema"),
    **_exports("misata.ddl", "from_ddl"),
    **_exports("misata.explain", "Explanation", "explain"),
    **_exports("misata.schema", "SchemaConfig"),
    **_exports("misata.db", "seed_database", "SeedReport"),
    **_exports("misata.introspect", "schema_from_db"),
    **_exports("misata.attestation", "Attestation", "attest"),
    **_exports("misata.rules.check", "check", "CheckReport"),
    **_exports("misata.fingerprint", "fingerprint"),
    **_exports("misata.tells", "realism_report", "RealismReport"),
    **_exports("misata.coherence", "coherence_audit", "CoherenceReport"),
    **_exports("misata.plugins", "generator", "GenContext"),
    **_exports("misata.interpretation", "SentenceResult"),
    **_exports("misata.errors", "MisataError", "MisataWarning", "SchemaValidationError",
        "InfeasibleSchema", "ConformanceWarning", "AttestationError"),
}

#: Former top-level name -> (module, attribute, where to read it from now).
#: Experimental submodules such as ``spark`` stay attributes of the package.
_MOVED: Dict[str, Tuple[str, str, str]] = {
    **{name: (module, attribute, f"use misata.experimental.{name}")
       for name, (module, attribute) in EXPERIMENTAL.items()
       if module != __name__ and name not in NOT_AT_ROOT},
    **{name: (module, attribute,
              f"import {'it' if attribute == name else attribute} from {module}")
       for name, (module, attribute) in INTERNAL.items()},
}

#: Private helpers earlier releases defined here -> their name in misata._shared.
_SHARED: Dict[str, str] = {
    "_attach_capsule": "attach_capsule",
    "_collect_batches": "collect_batches",
}

#: Moved names already warned about in this process.
_WARNED: Set[str] = set()

if TYPE_CHECKING:
    from misata import interpretation
    from misata.yaml_schema import load_schema
    from misata.ddl import from_ddl
    from misata.explain import Explanation, explain
    from misata.schema import SchemaConfig
    from misata.db import seed_database, SeedReport
    from misata.introspect import schema_from_db
    from misata.attestation import Attestation, attest
    from misata.rules.check import check, CheckReport
    from misata.fingerprint import fingerprint
    from misata.tells import realism_report, RealismReport
    from misata.coherence import coherence_audit, CoherenceReport
    from misata.plugins import generator, GenContext
    from misata.interpretation import SentenceResult
    from misata.errors import (
        MisataError, MisataWarning, SchemaValidationError, InfeasibleSchema, ConformanceWarning,
        AttestationError,
    )


def _load_moved(name: str) -> Any:
    """A moved name's object, warning the first time this process reads it here."""
    module, attribute, remedy = _MOVED[name]
    value = getattr(importlib.import_module(module), attribute)
    if name not in _WARNED:
        from misata.errors import MisataDeprecationWarning
        from misata.exceptions import warn
        # Recorded only once the warning is through, so a filter that turns it
        # into an error raises on every read rather than on the first alone.
        warn(f"misata.{name} is deprecated at the top level; {remedy}", MisataDeprecationWarning)
        _WARNED.add(name)
    return value


def __getattr__(name: str) -> Any:
    """Import a public name, a moved name, a shared helper or a submodule on first read."""
    target = _LAZY.get(name)
    if target is not None:
        module, attribute = target
        value = getattr(importlib.import_module(module), attribute)
    elif name in _MOVED:
        value = _load_moved(name)
    elif name in _SHARED:
        value = getattr(importlib.import_module("misata._shared"), _SHARED[name])
    elif (name.isidentifier() and not name.startswith("__")
          and importlib.util.find_spec(f"{__name__}.{name}") is not None):
        value = importlib.import_module(f"{__name__}.{name}")
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value


def __dir__() -> List[str]:
    """Core names, the ``experimental`` and ``errors`` namespaces, loaded submodules, dunders.

    Only submodules already imported are listed: ``inspect.getmembers`` and
    ``pydoc`` read every listed name, and importing every submodule would pull
    in optional extras (``misata.api`` needs FastAPI) and the whole engine.
    """
    loaded = {name for name, value in globals().items()
              if isinstance(value, types.ModuleType) and not name.startswith("_")
              and value.__name__ == f"{__name__}.{name}"}
    dunders = {name for name in globals() if name.startswith("__")}
    return sorted(dunders | loaded | {"experimental", "errors"} | set(__all__))


#: Every name the package resolves from a module, core or moved.
_HOMES: Dict[str, Tuple[str, str]] = {
    **{name: (module, attribute) for name, (module, attribute, _) in _MOVED.items()},
    **_LAZY,
}


class _Package(types.ModuleType):
    """The ``misata`` module, keeping exported functions bound over same-named submodules.

    Importing a submodule binds it on its package under its own name, so a
    plain ``import misata.explain`` anywhere would replace the exported
    ``explain`` function with the module; ``fingerprint`` shares the shape.
    A core name binds the object it resolves to instead. A moved name
    (``solve``) is not bound at all, so its next top-level read still goes
    through ``__getattr__`` and warns.
    """

    def __setattr__(self, name: str, value: Any) -> None:
        target = _HOMES.get(name)
        if target is not None and isinstance(value, types.ModuleType) and value.__name__ == target[0]:
            if name in _MOVED:
                return
            value = getattr(value, target[1])
        super().__setattr__(name, value)


sys.modules[__name__].__class__ = _Package


#: The core tier (misata._tiers.CORE), spelled out so static tools read it.
__all__ = [
    # Generate
    "generate", "generate_from_schema", "generate_stream",
    # Specs
    "parse", "load_schema", "from_ddl", "explain", "SchemaConfig",
    # Databases
    "seed_database", "schema_from_db",
    # Verify
    "attest", "check", "fingerprint", "realism_report", "coherence_audit",
    # Extend
    "generator",
    # Return types
    "SentenceResult", "Explanation", "Attestation", "CheckReport", "RealismReport",
    "CoherenceReport", "SeedReport", "GenContext",
    # Errors
    "MisataError", "MisataWarning", "SchemaValidationError", "InfeasibleSchema",
    "ConformanceWarning", "AttestationError",
]
