"""
Manifest-driven dbt unit test generation.

dbt unit tests are the accepted way to prove a model's SQL logic is right, and
almost nobody writes them for one documented reason: the fixtures are authored
by hand and rot. dbt's own guidance is to hand-write seed files, and every
survey of the space notes that no tooling generates them.

The specific failure this module removes: hand-written fixtures do not agree
with each other. Someone writes ``customers`` with ids 1, 2, 3 and ``orders``
referencing ``customer_id`` 7, the join produces zero rows, and the test either
passes vacuously or fails for a reason that has nothing to do with the model.
Misata generates every input in one pass, so the foreign keys across the
fixtures resolve by construction.

What this reads
---------------
``target/manifest.json``, which is authoritative rather than guessed:

  - ``depends_on.nodes`` gives the exact upstream refs and sources, and dbt
    requires *every* one of them to be declared as an ``input`` or compilation
    fails.
  - each upstream node's ``columns`` gives real column names and warehouse
    data types (from the project's own schema.yml).
  - the project's tests and constraints (``unique``, ``not_null``,
    ``accepted_values``, ``relationships`` to models, seeds and sources, the
    dbt_utils generic tests and model contracts), read by the same contract
    reader ``misata dbt-seed`` uses, so the fixtures satisfy them.
  - ``manifest['unit_tests']`` gives existing coverage, so we can report which
    models have none.

What this deliberately does NOT do
----------------------------------
It does not invent the ``expect`` rows. Knowing the expected output requires
knowing what the SQL does, and this module does not parse or execute SQL. It
emits the ``expect`` block with the model's real column names and leaves the
values for the author, clearly marked. A fixture that silently asserts the
wrong answer is worse than no fixture: it is the "noisy tests get ignored"
failure mode that keeps teams from adopting unit tests at all.

Usage::

    misata dbt-unit-test --select customer_orders
    misata dbt-unit-test --coverage
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, cast

import pandas as pd

from misata.dbt.contract import (
    DbtColumnSpec,
    DbtEntitySpec,
    ManifestError,
    build_schema_from_dbt,
    find_manifest,
    load_catalog,
    load_manifest,
    parse_manifest,
)
from misata.dbt.contract import map_data_type as _contract_type

__all__ = [
    "CoverageRow", "ManifestError", "UnitTestInput", "UnitTestPlan", "build_plan",
    "coerce_to_declared_types", "coverage", "extract_foreign_keys", "find_manifest",
    "fixture_csv", "generate_fixtures", "infer_foreign_keys_by_name", "load_catalog",
    "load_manifest", "map_data_type", "render_unit_test_yaml", "resolve_model",
]

#: How a fixture renders each column type the contract reader gives.
_FIXTURE_TYPES = {"int": "integer", "text": "string", "float": "float", "boolean": "boolean",
                  "date": "date", "datetime": "datetime", "time": "time"}
_SCHEMA_TYPES = {fixture: schema for schema, fixture in _FIXTURE_TYPES.items()}
_DEFAULT_TYPE = "string"


def map_data_type(data_type: Optional[str]) -> str:
    """How a fixture renders a column of this warehouse data type.

    The type comes from the contract reader's mapping. Undocumented types
    render as strings rather than raising: a fixture with a string column is
    still useful, and documentation on real projects is patchy.
    """
    return _FIXTURE_TYPES.get(_contract_type(data_type) or "", _DEFAULT_TYPE)


# --------------------------------------------------------------------------- #
# Model + input resolution
# --------------------------------------------------------------------------- #


@dataclass
class UnitTestInput:
    """One upstream dependency, resolved to a declarable dbt ``input``."""

    unique_id: str
    name: str
    kind: str                      # "model" | "source" | "seed" | "snapshot"
    ref_expr: str                  # ref('x') or source('a','b')
    columns: Dict[str, str]        # column name → Misata type
    rows: int
    fixture_name: str
    # (child column, parent input unique_id, parent column) for FKs on this input
    foreign_keys: List[Tuple[str, str, str]] = field(default_factory=list)

    @property
    def documented(self) -> bool:
        return bool(self.columns)


@dataclass
class UnitTestPlan:
    """Everything needed to emit one model's unit test, plus what we could not do."""

    model_name: str
    model_unique_id: str
    model_columns: List[str]
    inputs: List[UnitTestInput]
    warnings: List[str] = field(default_factory=list)
    skipped: Optional[str] = None
    has_existing_test: bool = False
    #: The project's contract, as the shared reader parsed it from the manifest.
    contract: List[DbtEntitySpec] = field(default_factory=list)

    @property
    def usable(self) -> bool:
        return self.skipped is None and bool(self.inputs)


def _model_nodes(manifest: Dict[str, Any]) -> Dict[str, Any]:
    return {
        uid: node
        for uid, node in manifest.get("nodes", {}).items()
        if node.get("resource_type") == "model"
    }


def resolve_model(manifest: Dict[str, Any], name: str) -> Tuple[str, Dict[str, Any]]:
    """Find a model by its name (not unique_id). Raises with candidates on miss."""
    models = _model_nodes(manifest)
    matches = [(uid, n) for uid, n in models.items() if n.get("name") == name]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        known = sorted(n["name"] for n in models.values())[:12]
        hint = ", ".join(known) if known else "none found"
        raise ManifestError(f"No model named '{name}'. Models in this project: {hint}")
    # Same model name in two packages: require the unique_id to disambiguate.
    ids = ", ".join(uid for uid, _ in matches)
    raise ManifestError(f"'{name}' is ambiguous across packages. Use one of: {ids}")


def _declared_keys(entities: List[DbtEntitySpec]) -> List[Tuple[str, str, str, str]]:
    by_key = {e.key: e for e in entities}
    out = []
    for entity in entities:
        for col in entity.columns:
            parent = by_key.get(col.relationship[0]) if col.relationship else None
            if entity.unique_id and parent is not None and parent.unique_id and col.relationship:
                out.append((entity.unique_id, col.name, parent.unique_id, col.relationship[1]))
    return out


def extract_foreign_keys(
    manifest: Dict[str, Any],
) -> List[Tuple[str, str, str, str]]:
    """The foreign keys the project declares, read by the shared contract reader.

    Returns ``(child_unique_id, child_column, parent_unique_id, parent_column)``
    for every ``relationships`` test and ``foreign_key`` constraint whose
    parent is a model, seed, snapshot or source in the manifest.

    This is the project's declared truth rather than a name-matching guess, so
    a fixture built from it produces joins that actually resolve.
    """
    return _declared_keys(parse_manifest(manifest))


def _looks_like_id(name: str) -> bool:
    return name == "id" or name.endswith("_id")


_MONEY_HINTS = (
    "amount", "price", "cost", "total", "revenue", "fee", "balance",
    "payment", "spend", "value", "mrr", "arr", "subtotal", "discount",
)


def _looks_like_money(name: str) -> bool:
    lowered = name.lower()
    return any(hint in lowered for hint in _MONEY_HINTS)


def infer_foreign_keys_by_name(
    inputs: List["UnitTestInput"],
) -> List[Tuple[str, str, str, str]]:
    """Infer FKs from naming convention, for projects with no relationships tests.

    Most real projects do not exhaustively declare ``relationships`` tests —
    dbt's own jaffle_shop declares none — and without a foreign key the child
    fixture points at parents that do not exist, the model's join returns no
    rows, and the unit test passes while proving nothing. That vacuous pass is
    the failure this whole module exists to prevent, so a conservative
    inference is better than none.

    The rules are deliberately narrow, and every hit is reported to the user as
    *inferred* rather than declared:

      - the child column must be id-shaped (``x_id``),
      - a candidate parent must have a column of exactly that name,
      - the column's stem must appear in the parent's name
        (``customer_id`` → ``stg_customers``), which is what distinguishes a
        real key from two tables that merely share a column name,
      - never self-referential.

    Returns ``(child_unique_id, child_column, parent_unique_id, parent_column)``.
    """
    out: List[Tuple[str, str, str, str]] = []
    for child in inputs:
        for col in child.columns:
            if not _looks_like_id(col) or col == "id":
                continue
            stem = col[: -len("_id")]
            if not stem:
                continue
            for parent in inputs:
                if parent.unique_id == child.unique_id:
                    continue
                if col not in parent.columns:
                    continue
                # The stem must name the parent, so `stg_orders.customer_id`
                # binds to `stg_customers` and not to some unrelated table that
                # happens to carry a `customer_id`.
                if stem.lower() in parent.name.lower():
                    out.append((child.unique_id, col, parent.unique_id, col))
                    break
    return out


def _columns_of(
    node: Dict[str, Any],
    unique_id: str,
    catalog: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, str], str]:
    """Resolve a node's columns, preferring the warehouse's own answer.

    Returns ``(columns, source)`` where source is "catalog" or "manifest", so
    the caller can tell the user how much to trust the result.

    The catalog wins because a manifest lists only documented columns, and
    documentation is routinely partial. Where neither declares a type, an
    id-shaped name is treated as an integer rather than defaulting to text: a
    key column filled with prose is useless for a join, and that is the whole
    point of these fixtures.
    """
    cat_node = None
    if catalog:
        cat_node = (catalog.get("nodes") or {}).get(unique_id) or (
            catalog.get("sources") or {}
        ).get(unique_id)

    if cat_node and cat_node.get("columns"):
        # Sort by the warehouse's ordinal position so the fixture's column
        # order matches the real relation.
        entries = sorted(
            cat_node["columns"].items(),
            key=lambda kv: (kv[1] or {}).get("index", 0),
        )
        return (
            {name: map_data_type((col or {}).get("type")) for name, col in entries},
            "catalog",
        )

    columns: Dict[str, str] = {}
    for col_name, col in (node.get("columns") or {}).items():
        declared = (col or {}).get("data_type")
        if declared:
            columns[col_name] = map_data_type(declared)
        else:
            columns[col_name] = "integer" if _looks_like_id(col_name) else _DEFAULT_TYPE
    return columns, "manifest"


def _ref_expression(unique_id: str, node: Dict[str, Any]) -> str:
    """The dbt expression that declares this node as an input."""
    if unique_id.startswith("source."):
        return f"source('{node.get('source_name')}', '{node.get('name')}')"
    return f"ref('{node.get('name')}')"


def _models_with_unit_tests(manifest: Dict[str, Any]) -> set:
    """unique_ids of models that already have at least one unit test."""
    covered = set()
    for ut in (manifest.get("unit_tests") or {}).values():
        # dbt records the tested model both by name and (in recent versions)
        # in depends_on; use whatever is present.
        for uid in (ut.get("depends_on") or {}).get("nodes", []):
            if uid.startswith("model."):
                covered.add(uid)
        name = ut.get("model")
        if name:
            for uid, node in _model_nodes(manifest).items():
                if node.get("name") == name:
                    covered.add(uid)
    return covered


def build_plan(
    manifest: Dict[str, Any],
    model_name: str,
    *,
    rows: int = 5,
    catalog: Optional[Dict[str, Any]] = None,
) -> UnitTestPlan:
    """Resolve one model into a complete, emittable unit test plan.

    Pass ``catalog`` (from :func:`load_catalog`) whenever it is available: it is
    the difference between a fixture that has every column the model reads and
    one that only has the documented subset.
    """
    model_uid, model = resolve_model(manifest, model_name)
    model_columns, model_col_source = _columns_of(model, model_uid, catalog)
    plan = UnitTestPlan(
        model_name=model_name,
        model_unique_id=model_uid,
        model_columns=list(model_columns.keys()),
        inputs=[],
        has_existing_test=model_uid in _models_with_unit_tests(manifest),
        contract=parse_manifest(manifest, catalog),
    )
    if catalog is None:
        plan.warnings.append(
            "No target/catalog.json found, so columns come from schema.yml "
            "documentation only, which is often incomplete. Run "
            "`dbt docs generate` for the warehouse's real column list and types."
        )

    # dbt's own documented limits on unit tests. Refuse rather than emit
    # something that cannot run.
    if model.get("language") != "sql":
        plan.skipped = (
            f"dbt unit tests support SQL models only; '{model_name}' is "
            f"{model.get('language')}."
        )
        return plan
    materialized = (model.get("config") or {}).get("materialized")
    if materialized == "materialized_view":
        plan.skipped = (
            f"dbt does not support unit tests on materialized views "
            f"('{model_name}' is {materialized})."
        )
        return plan

    all_fks = _declared_keys(plan.contract)
    upstream = (model.get("depends_on") or {}).get("nodes", [])
    if not upstream:
        plan.skipped = (
            f"'{model_name}' has no upstream refs or sources, so there is "
            "nothing to mock. Unit tests need at least one input."
        )
        return plan

    nodes = manifest.get("nodes", {})
    sources = manifest.get("sources", {})

    for uid in upstream:
        node = nodes.get(uid) or sources.get(uid)
        if node is None:
            plan.warnings.append(f"Upstream {uid} is not in the manifest; skipped.")
            continue
        kind = uid.split(".", 1)[0]
        columns, col_source = _columns_of(node, uid, catalog)
        if col_source == "manifest" and columns:
            plan.warnings.append(
                f"'{node.get('name')}' columns came from schema.yml, which may "
                "not list every column the model selects."
            )
        inp = UnitTestInput(
            unique_id=uid,
            name=str(node.get("name")),
            kind=kind,
            ref_expr=_ref_expression(uid, node),
            columns=columns,
            rows=rows,
            fixture_name=f"{model_name}__{node.get('name')}",
        )
        if not columns:
            plan.warnings.append(
                f"'{inp.name}' has no documented columns in the manifest, so its "
                "fixture cannot be generated. Add columns to its schema.yml, "
                "then re-run."
            )
        plan.inputs.append(inp)

    # Attach FKs, but only where BOTH sides are inputs of this test. A foreign
    # key pointing outside the mocked set cannot be honoured in a fixture.
    input_ids = {i.unique_id for i in plan.inputs}
    by_uid = {i.unique_id: i for i in plan.inputs}
    declared: set = set()
    for child_uid, child_col, parent_uid, parent_col in all_fks:
        if child_uid in input_ids and parent_uid in input_ids:
            child = by_uid[child_uid]
            if child_col in child.columns:
                child.foreign_keys.append((child_col, parent_uid, parent_col))
                declared.add((child_uid, child_col))

    # Fall back to naming convention for keys the project never declared,
    # otherwise the model's joins would find nothing to match.
    inferred = 0
    for child_uid, child_col, parent_uid, parent_col in infer_foreign_keys_by_name(
        plan.inputs
    ):
        if (child_uid, child_col) in declared:
            continue
        child = by_uid[child_uid]
        if any(c == child_col for c, _, _ in child.foreign_keys):
            continue
        child.foreign_keys.append((child_col, parent_uid, parent_col))
        inferred += 1
    if inferred:
        plan.warnings.append(
            f"{inferred} foreign key(s) were inferred from column naming because "
            "the project has no relationships test for them. Check them, and add "
            "relationships tests to make them explicit."
        )

    if not any(i.documented for i in plan.inputs):
        plan.skipped = (
            f"None of the inputs to '{model_name}' have documented columns. "
            "Misata will not guess column names; document them in schema.yml first."
        )
    return plan


# --------------------------------------------------------------------------- #
# Fixture generation
# --------------------------------------------------------------------------- #


def _input_entities(plan: UnitTestPlan, inputs: List[UnitTestInput]) -> List[DbtEntitySpec]:
    """The contract entity of each input, or one built from its columns alone."""
    from misata.dbt.contract import parse_target

    by_uid = {e.unique_id: e for e in plan.contract if e.unique_id}
    out = []
    for inp in inputs:
        entity = by_uid.get(inp.unique_id)
        if entity is None:
            key = parse_target(inp.ref_expr) or inp.name
            entity = DbtEntitySpec(
                name=inp.name, resource_type=inp.kind, source_file=Path("manifest.json"),
                unique_id=inp.unique_id,
                source_name=key.split(".", 1)[0] if inp.kind == "source" else None,
                columns=[DbtColumnSpec(name=c, data_type=_SCHEMA_TYPES.get(t))
                         for c, t in inp.columns.items()])
        out.append(entity)
    return out


def _add_plan_keys(schema: Any, inputs: List[UnitTestInput], table_of: Dict[str, str]) -> None:
    """Add the plan's foreign keys the contract does not declare (inferred by name)."""
    from misata.schema import Column, Relationship

    have = {(r.child_table, r.child_key) for r in schema.relationships}
    for inp in inputs:
        child = table_of.get(inp.unique_id)
        for column, parent_uid, parent_key in inp.foreign_keys:
            parent = table_of.get(parent_uid)
            if child is None or parent is None or (child, column) in have:
                continue
            schema.relationships.append(Relationship(
                parent_table=parent, child_table=child, parent_key=parent_key, child_key=column))
            schema.columns[child] = [
                Column(name=c.name, type="foreign_key", nullable=False) if c.name == column else c
                for c in schema.columns[child]]
            have.add((child, column))


def _natural_keys(schema: Any) -> None:
    """Make parent keys and id-shaped integer columns unique.

    Children need distinct parents to point at, or the model's joins fan out
    and the expected rows are no longer one per key.
    """
    parents = {(r.parent_table, r.parent_key) for r in schema.relationships}
    for table, cols in schema.columns.items():
        for col in cols:
            keyed = (table, col.name) in parents or (col.type == "int" and _looks_like_id(col.name))
            if keyed and col.type not in ("foreign_key", "categorical"):
                col.unique = True


def generate_fixtures(
    plan: UnitTestPlan, *, seed: int = 42
) -> Dict[str, "pd.DataFrame"]:
    """Generate one DataFrame per documented input, with FKs resolving.

    The inputs are translated by the shared contract reader, so each fixture
    satisfies the project's own ``unique``, ``not_null``, ``accepted_values``,
    ``relationships`` and dbt_utils tests and its model contracts. All inputs
    are generated in a single Misata run so foreign keys agree across
    fixtures, and the model's joins produce rows. A declaration the reader
    cannot translate is added to ``plan.warnings``.
    """
    import misata

    documented = [i for i in plan.inputs if i.documented]
    if not documented:
        return {}
    entities = _input_entities(plan, documented)
    schema, report = build_schema_from_dbt(
        entities, project_name=f"{plan.model_name}_unit_test",
        rows=max(i.rows for i in documented), seed=seed,
        relations=[e.key for e in entities])
    for item in report.untranslated:
        plan.warnings.append(f"{item.where}: {item.declaration} is not translated "
                             f"({item.reason}); the fixture may not satisfy it.")
    table_of = {key: table for table, key in report.relations.items()}
    uid_table = {e.unique_id: table_of[e.key] for e in entities
                 if e.unique_id and e.key in table_of}
    _add_plan_keys(schema, documented, uid_table)
    _natural_keys(schema)
    for table in schema.tables:
        table.row_count = next(i.rows for i in documented if uid_table.get(i.unique_id) == table.name)
    generated = misata.generate_from_schema(schema)

    out: Dict[str, "pd.DataFrame"] = {}
    for inp in documented:
        df = generated.get(uid_table.get(inp.unique_id, inp.name))
        if df is None:
            continue
        ordered = [c for c in inp.columns if c in df.columns]
        out[inp.fixture_name] = df[ordered].head(inp.rows).reset_index(drop=True)
    return out


# --------------------------------------------------------------------------- #
# YAML rendering
# --------------------------------------------------------------------------- #


def render_unit_test_yaml(plan: UnitTestPlan) -> str:
    """Render a valid dbt ``unit_tests`` block for this plan.

    Every upstream is declared as an input, because dbt fails compilation if a
    ref used by the model is missing from ``given``.
    """
    lines: List[str] = [
        "# Generated by `misata dbt-unit-test`.",
        "#",
        "# This file belongs in your models/ directory (dbt requires unit test",
        "# definitions there, not in tests/). The CSV fixtures it references",
        "# live in tests/fixtures/.",
        "#",
        "# PREREQUISITE: the upstream models must already exist in the warehouse.",
        "# dbt introspects each input relation to type a CSV fixture's columns, so",
        "# on a cold project `dbt test` fails with \"the relation doesn't exist\".",
        "# Run `dbt build` (or `dbt run`) once first, then the unit test works.",
        "#",
        "# The `given` inputs are complete and ready to run: every ref the model",
        "# uses is declared, and the foreign keys across the fixtures resolve.",
        "#",
        "# The `expect` rows are NOT filled in. Determining the correct output",
        "# requires knowing what the SQL should produce, which is your call, not",
        "# a guess Misata should make. The column names below are real, taken",
        "# from the model's own documentation.",
        "",
        "unit_tests:",
        f"  - name: test_{plan.model_name}",
        "    description: >",
        f"      Unit test for {plan.model_name}, with Misata-generated inputs.",
        f"    model: {plan.model_name}",
        "    given:",
    ]

    for inp in plan.inputs:
        lines.append(f"      - input: {inp.ref_expr}")
        if inp.documented:
            lines.append("        format: csv")
            lines.append(f"        fixture: {inp.fixture_name}")
        else:
            # Still declared (dbt requires it), but with an empty inline row set
            # so the test compiles and the gap is obvious.
            lines.append("        format: csv")
            lines.append("        rows: |")
            lines.append("          # TODO: no documented columns for "
                         f"{inp.name}; add them to schema.yml and re-run misata")
        if inp.foreign_keys:
            for child_col, _, parent_col in inp.foreign_keys:
                lines.append(
                    f"        # {inp.name}.{child_col} resolves to {parent_col}"
                )

    lines.append("    expect:")
    lines.append("      format: csv")
    lines.append("      rows: |")
    if plan.model_columns:
        lines.append("        " + ",".join(plan.model_columns))
        lines.append("        # TODO: one row per expected output row")
    else:
        lines.append("        # TODO: document this model's columns in "
                     "schema.yml so Misata can emit the header")
    lines.append("")
    return "\n".join(lines)


def coerce_to_declared_types(
    df: "pd.DataFrame", columns: Dict[str, str]
) -> "pd.DataFrame":
    """Render each value the way its *declared* type requires.

    This matters more than it looks. The engine's ``date`` type yields a
    timestamp (``2022-11-05 12:21:29``), so writing it straight into a fixture
    for a column the warehouse declares as ``date`` puts a time component into
    a date column. Depending on the adapter that either fails to cast or, worse,
    silently succeeds and quietly changes what a date comparison in the model
    means — a test that misleads is the thing this module exists to avoid.

    So the fixture is formatted against the type the project declared, not the
    type the generator happened to produce.
    """
    out = df.copy()
    for col, misata_type in columns.items():
        if col not in out.columns:
            continue
        series = out[col]
        if misata_type == "date":
            out[col] = pd.to_datetime(series, errors="coerce").dt.strftime("%Y-%m-%d")
        elif misata_type == "time":
            out[col] = pd.to_datetime(series, errors="coerce").dt.strftime("%H:%M:%S")
        elif misata_type == "datetime":
            # Seconds precision: nanoseconds are noise in a fixture and make
            # an expected-vs-actual comparison needlessly brittle.
            out[col] = pd.to_datetime(series, errors="coerce").dt.strftime(
                "%Y-%m-%d %H:%M:%S"
            )
        elif misata_type == "integer":
            # Never let an integer column serialise as 1.0.
            out[col] = pd.to_numeric(series, errors="coerce").astype("Int64")
        elif misata_type == "boolean":
            out[col] = series.map(
                lambda v: "" if pd.isna(v) else ("true" if bool(v) else "false")
            )
        elif misata_type == "float":
            # A fixture is read by people. 74.03978153304986 in an `amount`
            # column is noise, and full binary precision makes an
            # expected-vs-actual diff harder to eyeball. Money-shaped names get
            # 2dp; other floats get a readable 4.
            places = 2 if _looks_like_money(col) else 4
            out[col] = pd.to_numeric(series, errors="coerce").round(places)
    return out


def fixture_csv(df: "pd.DataFrame", columns: Optional[Dict[str, str]] = None) -> str:
    """Serialise a fixture to the CSV dbt expects: header row, no index.

    Pass ``columns`` (name → Misata type) to render values against their
    declared types; see :func:`coerce_to_declared_types`.
    """
    if columns:
        df = coerce_to_declared_types(df, columns)
    return cast(str, df.to_csv(index=False, lineterminator="\n"))


# --------------------------------------------------------------------------- #
# Coverage
# --------------------------------------------------------------------------- #


@dataclass
class CoverageRow:
    name: str
    unique_id: str
    has_unit_test: bool
    upstream_count: int
    documented: bool


def coverage(manifest: Dict[str, Any]) -> List[CoverageRow]:
    """Which models have a unit test, and which are ready for one.

    Sorted so the most useful targets come first: undocumented models cannot
    be generated for, so they sink to the bottom.
    """
    covered = _models_with_unit_tests(manifest)
    rows: List[CoverageRow] = []
    for uid, node in _model_nodes(manifest).items():
        upstream = (node.get("depends_on") or {}).get("nodes", [])
        rows.append(
            CoverageRow(
                name=str(node.get("name")),
                unique_id=uid,
                has_unit_test=uid in covered,
                upstream_count=len(upstream),
                documented=bool(node.get("columns")),
            )
        )
    rows.sort(key=lambda r: (r.has_unit_test, not r.documented, -r.upstream_count, r.name))
    return rows
