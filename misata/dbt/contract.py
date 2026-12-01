"""Read a dbt project's declared contract into a Misata schema.

One reader serves every dbt command. It reads ``target/manifest.json`` when the
project has one (with ``target/catalog.json`` beside it for warehouse types and
undocumented columns) and the project's properties YAML otherwise. Both are
parsed into the same intermediate form, :class:`DbtEntitySpec`, which one
translator turns into a :class:`~misata.schema.SchemaConfig`:

  ==========================================  ==========================================
  dbt declaration                             Misata schema
  ==========================================  ==========================================
  ``unique``, ``not_null``                    a unique column; no nulls
  ``accepted_values``                         a categorical column of exactly those values
  ``relationships`` to a seed or source       a foreign key with zero orphans
  ``dbt_utils.accepted_range``                numeric bounds, strict when ``inclusive: false``
  ``dbt_utils.expression_is_true``            a bound, an IN list or a column-to-column rule
  ``dbt_utils.unique_combination_of_columns`` composite uniqueness
  ``dbt_utils.not_empty_string``              holds by construction
  ``dbt_utils.relationships_where``           a foreign key (``to_condition`` is reported)
  ``data_type``, catalog types                the column type
  ``constraints:`` (model contracts)          primary_key, unique, not_null, foreign_key, check
  ==========================================  ==========================================

Expressions, from ``check`` constraints and ``expression_is_true``, go through
the CHECK translator :func:`misata.ddl.from_ddl` uses, so a rule means the same
thing whether it came from DDL or from dbt. Anything the reader cannot
translate is listed in :attr:`ContractReport.untranslated` with the reason, and
nothing is generated in its place.

Raw tables are what gets generated: ``seeds:`` and the tables of ``sources:``.
dbt builds models from those, so a model is generated only when a caller names
it in ``relations=``, as a unit test's mocked input.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterable, List, Optional, Tuple, Union, cast

import yaml

from misata.dbt import DbtProjectInfo, detect_dbt_project

if TYPE_CHECKING:
    from misata.schema import Column, Constraint, Relationship, SchemaConfig, Table

#: Resource types whose rows exist before dbt runs, and so are generated.
RAW_RESOURCE_TYPES = ("seed", "source")


# --------------------------------------------------------------------------- #
# Parsed dbt entities
# --------------------------------------------------------------------------- #


@dataclass
class DbtColumnSpec:
    """A column as the project declares it, with the tests that apply to it."""

    name: str
    description: Optional[str] = None
    data_type: Optional[str] = None
    unique: bool = False
    not_null: bool = False
    accepted_values: Optional[List[Any]] = None
    #: ``(relation key, field)`` from a ``relationships`` test or a
    #: ``foreign_key`` constraint. A relation key is a ref name, or
    #: ``source_name.table`` for a source.
    relationship: Optional[Tuple[str, str]] = None
    #: ``dbt_utils.accepted_range`` as ``(min_value, max_value)``.
    accepted_range: Optional[Tuple[Optional[float], Optional[float]]] = None
    range_inclusive: bool = True
    non_empty: bool = False
    #: A column-level ``expression_is_true`` of the form ``<op> <operand>``.
    expression: Optional[Tuple[str, Any]] = None
    #: ``check`` constraint expressions every row must satisfy.
    checks: List[str] = field(default_factory=list)
    #: ``dbt_utils.expression_is_true`` expressions, as complete rules.
    expressions: List[str] = field(default_factory=list)
    skipped_tests: List[str] = field(default_factory=list)
    skip_reasons: List[str] = field(default_factory=list)


@dataclass
class DbtEntityTest:
    """A test or constraint on a whole relation.

    ``kind`` is ``unique_combination`` or ``unique_key`` (from a test or a
    constraint; payload: the columns), ``inequality``
    (payload: ``(column, operator, column or number)``), ``expression`` (an
    ``expression_is_true`` of any other shape) or ``check`` (a ``check``
    constraint); the last two carry a boolean SQL expression.
    """

    kind: str
    payload: Any


@dataclass
class DbtEntitySpec:
    """A seed, source table, model or snapshot and everything declared on it."""

    name: str
    resource_type: str
    source_file: Path
    description: Optional[str] = None
    columns: List[DbtColumnSpec] = field(default_factory=list)
    entity_tests: List[DbtEntityTest] = field(default_factory=list)
    skipped_tests: List[str] = field(default_factory=list)
    skip_reasons: List[str] = field(default_factory=list)
    source_name: Optional[str] = None
    schema: Optional[str] = None
    database: Optional[str] = None
    identifier: Optional[str] = None
    unique_id: Optional[str] = None
    contract_enforced: bool = False
    #: A seed shipped by an installed package: dbt loads it, Misata does not.
    from_package: bool = False

    @property
    def key(self) -> str:
        """How the project refers to it: the ref name, or ``source_name.table``."""
        if self.resource_type == "source":
            return f"{self.source_name}.{self.name}"
        return self.name

    def column(self, name: str) -> DbtColumnSpec:
        """The named column, declared on first use."""
        for col in self.columns:
            if col.name == name:
                return col
        col = DbtColumnSpec(name=name)
        self.columns.append(col)
        return col


@dataclass(frozen=True)
class Untranslated:
    """A declaration the reader could not translate, and why."""

    where: str
    declaration: str
    reason: str


@dataclass(frozen=True)
class SourcePlacement:
    """Where dbt reads a source table from."""

    source_name: str
    name: str
    schema: Optional[str]
    identifier: str
    database: Optional[str] = None

    @property
    def relation(self) -> str:
        return ".".join(p for p in (self.database, self.schema, self.identifier) if p)


@dataclass
class ContractReport:
    """What the reader read, what it translated, and what it could not."""

    source: str = "yaml"
    yml_files_read: int = 0
    entities: List[DbtEntitySpec] = field(default_factory=list)
    targets: List[str] = field(default_factory=list)
    relationships_translated: int = 0
    accepted_values_translated: int = 0
    unique_translated: int = 0
    not_null_translated: int = 0
    dbt_utils_translated: int = 0
    constraints_translated: int = 0
    skipped_tests: List[str] = field(default_factory=list)
    untranslated: List[Untranslated] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    #: ``(table, column)`` pairs written as plain dates, without a time.
    date_only_columns: List[Tuple[str, str]] = field(default_factory=list)
    #: Generated table name to where its source reads it.
    placements: Dict[str, SourcePlacement] = field(default_factory=dict)
    #: Generated table name to the relation key it was read from.
    relations: Dict[str, str] = field(default_factory=dict)

    def untranslate(self, where: str, declaration: str, reason: str) -> None:
        self.untranslated.append(Untranslated(where, declaration, reason))
        self.skipped_tests.append(declaration)

    def summary(self) -> str:
        read = (f"Read {self.yml_files_read} properties file(s)" if self.source == "yaml"
                else "Read target/manifest.json")
        lines = [
            f"{read}, {len(self.entities)} declared entit(ies), "
            f"generating {len(self.targets)} table(s): {', '.join(self.targets)}",
            f"Translated: {self.relationships_translated} relationships, "
            f"{self.accepted_values_translated} accepted_values, "
            f"{self.unique_translated} unique, {self.not_null_translated} not_null"
            + (f", {self.dbt_utils_translated} dbt_utils" if self.dbt_utils_translated else "")
            + (f", {self.constraints_translated} constraints"
               if self.constraints_translated else ""),
        ]
        if self.untranslated:
            lines.append(f"Not translated ({len(self.untranslated)}), so not guaranteed:")
            lines.extend(f"  {u.where}: {u.declaration} ({u.reason})" for u in self.untranslated)
        lines.extend(self.warnings)
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Tests and constraints, shared by the YAML and manifest readers
# --------------------------------------------------------------------------- #

_TARGET_RE = re.compile(
    r"""(ref|source)\(\s*['"]([^'"]+)['"]\s*(?:,\s*['"]([^'"]+)['"]\s*)?""")
_COL_EXPR_RE = re.compile(r"^\s*(>=|<=|>|<)\s*([A-Za-z_][A-Za-z0-9_]*|-?\d+(?:\.\d+)?)\s*$")
_ROW_EXPR_RE = re.compile(
    r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(>=|<=|>|<)\s*"
    r"([A-Za-z_][A-Za-z0-9_]*|-?\d+(?:\.\d+)?)\s*$"
)
_NOT_A_TARGET = "names neither ref() nor source()"


def parse_target(expr: Any) -> Optional[str]:
    """The relation key in ``ref('x')``, ``ref('pkg', 'x')`` or ``source('s', 't')``."""
    m = _TARGET_RE.search(str(expr or ""))
    if not m:
        return None
    kind, first, second = m.groups()
    if kind == "source":
        return f"{first}.{second}" if second else None
    return second or first


def _number(value: Any) -> Any:
    try:
        return float(value)
    except (TypeError, ValueError):
        return value


def _skip(spec: Any, declaration: str, reason: str) -> None:
    spec.skipped_tests.append(declaration)
    spec.skip_reasons.append(reason)


def _test_args(spec: Any) -> Dict[str, Any]:
    """A generic test's arguments, in the dbt 1.9+ ``arguments:`` form or inline."""
    if not isinstance(spec, dict):
        return {}
    merged = {k: v for k, v in spec.items() if k not in ("arguments", "config")}
    if isinstance(spec.get("arguments"), dict):
        merged.update(spec["arguments"])
    return merged


def _named_tests(raw: Dict[str, Any]) -> Iterable[Tuple[str, Dict[str, Any]]]:
    """``(test name, arguments)`` for each entry of ``data_tests:`` or ``tests:``."""
    for t in raw.get("data_tests", raw.get("tests", [])) or []:
        if isinstance(t, str):
            yield t, {}
        elif isinstance(t, dict) and len(t) == 1:
            name, spec = next(iter(t.items()))
            yield str(name), _test_args(spec)
        else:
            yield str(t), {"__malformed__": True}


def _relationship(col: DbtColumnSpec, args: Dict[str, Any], name: str) -> None:
    target, fld = parse_target(args.get("to")), args.get("field")
    if not (target and fld):
        _skip(col, f"{name}(to={args.get('to')!r})", _NOT_A_TARGET)
        return
    col.relationship = (target, str(fld))
    if args.get("to_condition"):
        _skip(col, f"{name} to_condition {args['to_condition']!r}",
              "the parent rows are drawn from the whole parent table")


def _accepted_values(col: DbtColumnSpec, args: Dict[str, Any], name: str) -> None:
    values = args.get("values")
    if isinstance(values, list) and values:
        col.accepted_values = list(values)
    else:
        _skip(col, name, "declares no values")


def _accepted_range(col: DbtColumnSpec, args: Dict[str, Any], name: str) -> None:
    lo, hi = args.get("min_value"), args.get("max_value")
    if lo is None and hi is None:
        _skip(col, name, "declares neither min_value nor max_value")
        return
    col.accepted_range = (float(lo) if lo is not None else None,
                          float(hi) if hi is not None else None)
    col.range_inclusive = args.get("inclusive", True) is not False


def _column_expression(col: DbtColumnSpec, args: Dict[str, Any], name: str) -> None:
    expr = str(args.get("expression", "")).strip()
    if not expr:
        _skip(col, name, "declares no expression")
        return
    m = _COL_EXPR_RE.match(expr)
    if m:
        col.expression = (m.group(1), _number(m.group(2)))
    col.expressions.append(f"{col.name} {expr}")


def _set_flag(attr: str) -> Callable[[DbtColumnSpec, Dict[str, Any], str], None]:
    def apply(col: DbtColumnSpec, args: Dict[str, Any], name: str) -> None:
        setattr(col, attr, True)
    return apply


_COLUMN_TESTS: Dict[str, Callable[[DbtColumnSpec, Dict[str, Any], str], None]] = {
    "unique": _set_flag("unique"),
    "not_null": _set_flag("not_null"),
    "accepted_values": _accepted_values,
    "relationships": _relationship,
    "dbt_utils.relationships_where": _relationship,
    "dbt_utils.accepted_range": _accepted_range,
    "dbt_utils.not_empty_string": _set_flag("non_empty"),
    "dbt_utils.expression_is_true": _column_expression,
}


def apply_column_test(col: DbtColumnSpec, name: str, args: Dict[str, Any]) -> None:
    """Record one generic test declared on a column."""
    handler = _COLUMN_TESTS.get(name)
    if handler is None or args.get("__malformed__"):
        _skip(col, name, "no translation for this test; the data may not satisfy it")
        return
    handler(col, args, name)


def apply_entity_test(entity: DbtEntitySpec, name: str, args: Dict[str, Any]) -> None:
    """Record one generic test declared on a whole seed, source or model."""
    if name == "dbt_utils.unique_combination_of_columns":
        combo = args.get("combination_of_columns")
        if isinstance(combo, list) and combo:
            entity.entity_tests.append(DbtEntityTest("unique_combination", [str(c) for c in combo]))
        else:
            _skip(entity, name, "declares no combination_of_columns")
    elif name == "dbt_utils.expression_is_true" and args.get("expression"):
        expr = str(args["expression"]).strip()
        m = _ROW_EXPR_RE.match(expr)
        if m:
            entity.entity_tests.append(DbtEntityTest(
                "inequality", (m.group(1), m.group(2), _number(m.group(3)))))
        else:
            entity.entity_tests.append(DbtEntityTest("expression", expr))
    else:
        _skip(entity, name, "no translation for this test; the data may not satisfy it")


def apply_column_constraint(col: DbtColumnSpec, raw: Any) -> None:
    """Record one entry of a column's ``constraints:`` (a model contract)."""
    kind = str((raw or {}).get("type", "")).lower() if isinstance(raw, dict) else ""
    if kind == "not_null":
        col.not_null = True
    elif kind == "unique":
        col.unique = True
    elif kind == "primary_key":
        col.unique = col.not_null = True
    elif kind == "check" and raw.get("expression"):
        col.checks.append(str(raw["expression"]))
    elif kind == "foreign_key":
        to_columns = raw.get("to_columns") or []
        target = parse_target(raw.get("to"))
        if target and len(to_columns) == 1:
            col.relationship = (target, str(to_columns[0]))
        else:
            _skip(col, f"foreign_key {raw.get('to') or raw.get('expression')!r}",
                  "only a single-column key to a ref() or source() is translated")
    else:
        _skip(col, f"constraint {kind or raw!r}", "not a constraint type Misata translates")


def apply_entity_constraint(entity: DbtEntitySpec, raw: Any) -> None:
    """Record one entry of a model's ``constraints:``."""
    if not isinstance(raw, dict):
        _skip(entity, f"constraint {raw!r}", "not a constraint type Misata translates")
        return
    kind = str(raw.get("type", "")).lower()
    columns = [str(c) for c in raw.get("columns") or []]
    if kind == "check" and raw.get("expression"):
        entity.entity_tests.append(DbtEntityTest("check", str(raw["expression"])))
    elif kind in ("primary_key", "unique") and len(columns) > 1:
        entity.entity_tests.append(DbtEntityTest("unique_key", columns))
        for name in columns:
            entity.column(name).not_null |= kind == "primary_key"
    elif kind == "foreign_key" and len(columns) > 1:
        _skip(entity, f"foreign_key ({', '.join(columns)})",
              "a composite foreign key is not translated")
    elif kind in ("primary_key", "unique", "not_null", "foreign_key") and columns:
        for name in columns:
            apply_column_constraint(entity.column(name), {**raw, "type": kind})
    else:
        _skip(entity, f"constraint {kind or raw!r}", "not a constraint type Misata translates")


# --------------------------------------------------------------------------- #
# Reading the properties YAML
# --------------------------------------------------------------------------- #


def _yaml_column(raw: Dict[str, Any], column_types: Dict[str, Any]) -> DbtColumnSpec:
    name = str(raw.get("name", ""))
    declared = raw.get("data_type") or column_types.get(name)
    col = DbtColumnSpec(name=name, description=raw.get("description"),
                        data_type=str(declared).lower() if declared else None)
    for test_name, args in _named_tests(raw):
        apply_column_test(col, test_name, args)
    for constraint in raw.get("constraints") or []:
        apply_column_constraint(col, constraint)
    return col


def _yaml_entity(raw: Dict[str, Any], resource_type: str, path: Path,
                 **placement: Any) -> DbtEntitySpec:
    config = raw.get("config") or {}
    contract = config.get("contract") or raw.get("contract") or {}
    entity = DbtEntitySpec(
        name=str(raw["name"]), resource_type=resource_type, source_file=path,
        description=raw.get("description"),
        contract_enforced=bool(isinstance(contract, dict) and contract.get("enforced")),
        **placement,
    )
    column_types = config.get("column_types") or {}
    entity.columns = [_yaml_column(c, column_types) for c in raw.get("columns") or []
                      if isinstance(c, dict) and c.get("name")]
    for test_name, args in _named_tests(raw):
        apply_entity_test(entity, test_name, args)
    for constraint in raw.get("constraints") or []:
        apply_entity_constraint(entity, constraint)
    return entity


def _yaml_sources(data: Dict[str, Any], path: Path) -> List[DbtEntitySpec]:
    out = []
    for source in data.get("sources") or []:
        if not isinstance(source, dict) or not source.get("name"):
            continue
        source_name = str(source["name"])
        for table in source.get("tables") or []:
            if not isinstance(table, dict) or not table.get("name"):
                continue
            out.append(_yaml_entity(
                table, "source", path, source_name=source_name,
                schema=str(source.get("schema") or source_name),
                database=source.get("database"),
                identifier=str(table.get("identifier") or table["name"]),
            ))
    return out


def _yaml_files(project: DbtProjectInfo) -> List[Path]:
    roots = [project.project_root / p for p in project.model_paths] + [project.seeds_dir_abs]
    seen: Dict[Path, None] = {}
    for base in roots:
        if base.is_dir():
            for yml in sorted([*base.rglob("*.yml"), *base.rglob("*.yaml")]):
                seen.setdefault(yml, None)
    return list(seen)


def parse_dbt_properties(project: DbtProjectInfo) -> Tuple[List[DbtEntitySpec], int]:
    """Every seed, source table and model the project's properties YAML declares.

    Returns ``(entities, files read)``. Files that are not dbt properties
    (no ``seeds:``, ``models:`` or ``sources:``) are not counted.
    """
    entities: List[DbtEntitySpec] = []
    files_read = 0
    for yml in _yaml_files(project):
        try:
            data = yaml.safe_load(yml.read_text(encoding="utf-8")) or {}
        except (OSError, ValueError, yaml.YAMLError):
            continue
        if not isinstance(data, dict):
            continue
        found = _yaml_sources(data, yml)
        for section, resource_type in (("seeds", "seed"), ("models", "model"),
                                       ("snapshots", "snapshot")):
            found += [_yaml_entity(raw, resource_type, yml) for raw in data.get(section) or []
                      if isinstance(raw, dict) and raw.get("name")]
        if found:
            files_read += 1
            entities += found
    return entities, files_read


# --------------------------------------------------------------------------- #
# Reading the manifest
# --------------------------------------------------------------------------- #


class ManifestError(RuntimeError):
    """The manifest is missing or unusable, with a fix in the message."""


def find_manifest(project_dir: Optional[Path] = None) -> Path:
    """Locate ``target/manifest.json``, walking upward from ``project_dir``."""
    start = (project_dir or Path.cwd()).resolve()
    for candidate in [start, *start.parents]:
        manifest = candidate / "target" / "manifest.json"
        if manifest.is_file():
            return manifest
        if (candidate / "dbt_project.yml").is_file():
            raise ManifestError(
                f"Found a dbt project at {candidate} but no target/manifest.json. "
                "Run `dbt parse` (or any dbt command) first to produce it."
            )
    raise ManifestError(
        "No dbt project found (looked for dbt_project.yml walking upward). "
        "Run this from inside a dbt project, or pass --project-dir."
    )


def load_manifest(path: Path) -> Dict[str, Any]:
    """Read a manifest, refusing a file that is not one."""
    try:
        with path.open(encoding="utf-8") as fh:
            manifest = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestError(f"Could not read {path}: {exc}") from exc
    if not isinstance(manifest, dict) or "nodes" not in manifest:
        raise ManifestError(f"{path} does not look like a dbt manifest (no 'nodes' key).")
    return cast(Dict[str, Any], manifest)


def load_catalog(manifest_path: Path) -> Optional[Dict[str, Any]]:
    """``catalog.json`` beside the manifest, written by ``dbt docs generate``.

    A manifest lists only the columns someone documented; the catalog is the
    warehouse's own list, with real types and ordinal positions, so where it
    exists it decides which columns a relation has. Returns None when absent.
    """
    catalog_path = manifest_path.parent / "catalog.json"
    if not catalog_path.is_file():
        return None
    try:
        with catalog_path.open(encoding="utf-8") as fh:
            catalog = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None
    return catalog if isinstance(catalog, dict) and "nodes" in catalog else None


def catalog_columns(catalog: Optional[Dict[str, Any]], unique_id: str) -> List[Tuple[str, str]]:
    """``(name, warehouse type)`` for a relation, in the warehouse's column order."""
    if not catalog:
        return []
    node = ((catalog.get("nodes") or {}).get(unique_id)
            or (catalog.get("sources") or {}).get(unique_id))
    if not node or not node.get("columns"):
        return []
    entries = sorted(node["columns"].items(), key=lambda kv: (kv[1] or {}).get("index", 0))
    return [(name, str((col or {}).get("type") or "")) for name, col in entries]


def _manifest_columns(node: Dict[str, Any], uid: str,
                      catalog: Optional[Dict[str, Any]]) -> List[DbtColumnSpec]:
    documented = node.get("columns") or {}
    column_types = (node.get("config") or {}).get("column_types") or {}
    in_warehouse = catalog_columns(catalog, uid)
    names = [n for n, _ in in_warehouse] or list(documented)
    warehouse_types = dict(in_warehouse)
    out = []
    for name in names:
        doc = documented.get(name) or {}
        declared = doc.get("data_type") or column_types.get(name) or warehouse_types.get(name)
        col = DbtColumnSpec(name=name, description=doc.get("description") or None,
                            data_type=str(declared).lower() if declared else None)
        for constraint in doc.get("constraints") or []:
            apply_column_constraint(col, constraint)
        out.append(col)
    return out


def _manifest_entity(uid: str, node: Dict[str, Any],
                     catalog: Optional[Dict[str, Any]]) -> DbtEntitySpec:
    resource_type = str(node.get("resource_type") or uid.split(".", 1)[0])
    contract = node.get("contract") or (node.get("config") or {}).get("contract") or {}
    entity = DbtEntitySpec(
        name=str(node.get("name")), resource_type=resource_type,
        source_file=Path(str(node.get("original_file_path") or "target/manifest.json")),
        description=node.get("description") or None, unique_id=uid,
        contract_enforced=bool(isinstance(contract, dict) and contract.get("enforced")),
        columns=_manifest_columns(node, uid, catalog),
    )
    if resource_type == "source":
        entity.source_name = str(node.get("source_name"))
        entity.schema = node.get("schema") or entity.source_name
        entity.database = node.get("database")
        entity.identifier = str(node.get("identifier") or entity.name)
    for constraint in node.get("constraints") or []:
        apply_entity_constraint(entity, constraint)
    return entity


def _attach_manifest_test(node: Dict[str, Any], by_uid: Dict[str, DbtEntitySpec],
                          by_key: Dict[str, DbtEntitySpec]) -> None:
    meta = node.get("test_metadata") or {}
    kwargs = dict(meta.get("kwargs") or {})
    owner = by_uid.get(str(node.get("attached_node"))) or by_key.get(
        parse_target(kwargs.get("model")) or "")
    if owner is None or not meta.get("name"):
        return
    name = f"{meta['namespace']}.{meta['name']}" if meta.get("namespace") else str(meta["name"])
    column = node.get("column_name") or kwargs.get("column_name")
    args = {k: v for k, v in kwargs.items() if k not in ("column_name", "model")}
    if column:
        apply_column_test(owner.column(str(column)), name, args)
    else:
        apply_entity_test(owner, name, args)


def parse_manifest(manifest: Dict[str, Any],
                   catalog: Optional[Dict[str, Any]] = None) -> List[DbtEntitySpec]:
    """Every seed, source table, model and snapshot in a manifest, with its tests.

    Generic tests are separate manifest nodes; each is attached to the
    relation it tests, so the result has the same shape as the YAML reader's.
    """
    relations = {uid: node for uid, node in (manifest.get("nodes") or {}).items()
                 if node.get("resource_type") in ("seed", "model", "snapshot")}
    relations.update(manifest.get("sources") or {})
    by_uid = {uid: _manifest_entity(uid, node, catalog) for uid, node in relations.items()}
    root = (manifest.get("metadata") or {}).get("project_name")
    for uid, entity in by_uid.items():
        package = relations[uid].get("package_name")
        entity.from_package = bool(entity.resource_type == "seed" and root and package
                                   and package != root)
    by_key = {e.key: e for e in by_uid.values()}
    for node in (manifest.get("nodes") or {}).values():
        if node.get("resource_type") == "test" and node.get("test_metadata"):
            _attach_manifest_test(node, by_uid, by_key)
    return list(by_uid.values())


# --------------------------------------------------------------------------- #
# Translation to a Misata schema
# --------------------------------------------------------------------------- #

_DATA_TYPE_MAP: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"bool"), "boolean"),
    (re.compile(r"^timestamp|^datetime"), "datetime"),
    (re.compile(r"^date$"), "date"),
    (re.compile(r"^time$"), "time"),
    (re.compile(r"(^|[^a-z])(big|small|tiny|huge|u)?int(eger|\d+)?\b|serial"), "int"),
    (re.compile(r"float|double|real|numeric|decimal|number|money"), "float"),
    (re.compile(r"char|text|string|varchar|uuid"), "text"),
]


def map_data_type(data_type: Optional[str]) -> Optional[str]:
    """The Misata column type for a warehouse data type, or None when unknown."""
    lowered = str(data_type or "").strip().lower()
    for pattern, misata_type in _DATA_TYPE_MAP:
        if lowered and pattern.search(lowered):
            return misata_type
    return None


def _looks_like_id(name: str) -> bool:
    return name == "id" or name.endswith("_id")


def _split_conjuncts(body: str) -> List[str]:
    """The AND-joined parts of an expression, keeping ``BETWEEN x AND y`` whole."""
    held: List[str] = []

    def hold(m: re.Match) -> str:
        held.append(m.group(0))
        return f"\x00{len(held) - 1}\x00"

    masked = re.sub(r"\bBETWEEN\s+\S+\s+AND\s+\S+", hold, body, flags=re.I)
    parts = re.split(r"\bAND\b", masked, flags=re.I)
    return [re.sub(r"\x00(\d+)\x00", lambda m: held[int(m.group(1))], p).strip()
            for p in parts if p.strip()]


def _strip_parens(body: str) -> str:
    from misata.ddl import _balanced

    body = body.strip()
    while body.startswith("(") and _balanced(body, 0) == body[1:-1]:
        body = body[1:-1].strip()
    return body


@dataclass
class _Rules:
    """What one relation's expressions translate to."""

    by_column: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    pairs: List[Tuple[str, str, Any]] = field(default_factory=list)


class _Translator:
    """Turns the chosen entities into tables, columns and relationships."""

    def __init__(self, chosen: List[DbtEntitySpec], report: ContractReport, rows: int,
                 reserved: Iterable[str] = ()) -> None:
        from misata.semantic import SemanticInference

        self.report = report
        self.rows = rows
        self.inference = SemanticInference()
        self.table_of = _table_names(chosen, report, reserved)
        self.relationships: List["Relationship"] = []

    # -- expressions -------------------------------------------------------

    def rules(self, bodies: Iterable[Tuple[str, str, str]]) -> _Rules:
        """Translate ``(where, expression, counter)`` with the DDL CHECK translator.

        Each conjunct of an expression is translated on its own, so a rule the
        translator cannot read is reported by itself rather than dropping the
        rest of the expression with it.
        """
        from misata.ddl import _column_pairs, _parse_check, _without_null_guard

        out = _Rules()
        for where, body, counter in bodies:
            translated = False
            for part in _split_conjuncts(_strip_parens(_without_null_guard(body))):
                parsed, pairs = _parse_check(part), _column_pairs(part)
                if not parsed and not pairs:
                    self.report.untranslate(where, part, "beyond the CHECK translator "
                                            "(OR, arithmetic or a function call)")
                    continue
                translated = True
                for column, rule in parsed.items():
                    out.by_column.setdefault(column, {}).update(rule)
                out.pairs.extend(pairs)
            if translated:
                setattr(self.report, counter, getattr(self.report, counter) + 1)
        return out

    @staticmethod
    def expression_bodies(entity: DbtEntitySpec) -> List[Tuple[str, str, str]]:
        """Every boolean rule declared on a relation, with the counter it adds to."""
        utils, constraint = "dbt_utils_translated", "constraints_translated"
        bodies: List[Tuple[str, str, str]] = []
        for col in entity.columns:
            where = f"{entity.key}.{col.name}"
            bodies += [(where, check, constraint) for check in col.checks]
            bodies += [(where, expr, utils) for expr in col.expressions]
            if col.accepted_range is not None:
                lo, hi = col.accepted_range
                lo_op, hi_op = (">=", "<=") if col.range_inclusive else (">", "<")
                bounds = [f"{col.name} {op} {bound!r}"
                          for op, bound in ((lo_op, lo), (hi_op, hi)) if bound is not None]
                bodies.append((where, " AND ".join(bounds), utils))
        for test in entity.entity_tests:
            if test.kind in ("check", "expression"):
                bodies.append((entity.key, str(test.payload),
                               constraint if test.kind == "check" else utils))
            elif test.kind == "inequality":
                a, op, b = test.payload
                bodies.append((entity.key, f"{a} {op} {b}", utils))
        return bodies

    # -- columns -----------------------------------------------------------

    def _count(self, spec: DbtColumnSpec) -> None:
        self.report.unique_translated += int(spec.unique)
        self.report.not_null_translated += int(spec.not_null)
        self.report.dbt_utils_translated += int(spec.non_empty)

    def column(self, entity: DbtEntitySpec, spec: DbtColumnSpec) -> "Column":
        from misata.schema import Column

        self._count(spec)
        where = f"{entity.key}.{spec.name}"
        for declaration, reason in zip(spec.skipped_tests, spec.skip_reasons, strict=True):
            self.report.untranslate(where, declaration, reason)
        if spec.relationship is not None:
            parent = self.table_of.get(spec.relationship[0])
            if parent is not None:
                return self._foreign_key(entity, spec, parent)
            self.report.warnings.append(
                f"'{where}' references '{spec.relationship[0]}', which is not generated; "
                f"its values are not drawn from it.")
            self.report.untranslate(where, f"relationships to {spec.relationship[0]}",
                                    "the parent is not among the generated tables")
        if spec.accepted_values:
            self.report.accepted_values_translated += 1
            return Column(name=spec.name, type="categorical",
                          distribution_params={"choices": list(spec.accepted_values)},
                          nullable=False, unique=spec.unique, description=spec.description)
        misata_type, params = self._typed(spec)
        if misata_type == "date" and (spec.data_type == "date" or spec.name == "date"
                                      or spec.name.endswith("_date")):
            self.report.date_only_columns.append((self.table_of[entity.key], spec.name))
        return Column(name=spec.name, type=misata_type, distribution_params=params,
                      nullable=False,
                      unique=spec.unique or (spec.name == "id" and misata_type == "int"),
                      description=spec.description)

    def _foreign_key(self, entity: DbtEntitySpec, spec: DbtColumnSpec, parent: str) -> "Column":
        from misata.schema import Column, Relationship

        self.relationships.append(Relationship(
            parent_table=parent, child_table=self.table_of[entity.key],
            parent_key=spec.relationship[1] if spec.relationship else "id",
            child_key=spec.name))
        self.report.relationships_translated += 1
        return Column(name=spec.name, type="foreign_key", nullable=False,
                      unique=spec.unique, description=spec.description)

    def _typed(self, spec: DbtColumnSpec) -> Tuple[str, Dict[str, Any]]:
        misata_type = map_data_type(spec.data_type)
        params: Dict[str, Any] = {}
        if misata_type in (None, "text", "int", "float"):
            inferred = self.inference.infer_column(spec.name)
            if inferred is not None and misata_type in (None, inferred[0]):
                misata_type, params = inferred
        if misata_type is None and _looks_like_id(spec.name):
            misata_type, params = "int", {"min": 1, "max": max(self.rows * 10, 1000)}
        return misata_type or "text", params

    # -- relations ---------------------------------------------------------

    def table(self, entity: DbtEntitySpec) -> Optional[Tuple["Table", List["Column"]]]:
        from misata.schema import Table

        name = self.table_of[entity.key]
        for declaration, reason in zip(entity.skipped_tests, entity.skip_reasons, strict=True):
            self.report.untranslate(entity.key, declaration, reason)
        cols = [self.column(entity, spec) for spec in entity.columns]
        rules = self.rules(self.expression_bodies(entity))
        cols = [_with_rules(c, rules.by_column.get(c.name), entity.key, self.report) for c in cols]
        missing = sorted(set(rules.by_column) - {c.name for c in cols})
        for column in missing:
            self.report.untranslate(entity.key, f"rule on {column}",
                                    "the column is not declared on this relation")
        constraints = self._constraints(entity, name, rules)
        if not cols:
            self.report.warnings.append(
                f"'{entity.key}' declares no columns in its properties; skipped.")
            return None
        return Table(name=name, row_count=self.rows, description=entity.description,
                     columns=[c.name for c in cols], constraints=constraints), cols

    def _constraints(self, entity: DbtEntitySpec, name: str, rules: _Rules) -> List["Constraint"]:
        from misata.schema import Constraint

        out = []
        for test in entity.entity_tests:
            if test.kind in ("unique_combination", "unique_key"):
                out.append(Constraint(name=f"{name}_unique_{'_'.join(test.payload)}",
                                      type="unique_combination", group_by=list(test.payload),
                                      action="drop"))
                counter = ("dbt_utils_translated" if test.kind == "unique_combination"
                           else "constraints_translated")
                setattr(self.report, counter, getattr(self.report, counter) + 1)
        for a, op, b in rules.pairs:
            out.append(Constraint(name=f"{name}_{a}_{op}_{b}", type="inequality",
                                  column_a=a, operator=op, column_b=b))
        return out


def _with_rules(col: "Column", rule: Optional[Dict[str, Any]], where: str,
                report: ContractReport) -> "Column":
    """Fold translated expression rules into a column, as ``from_ddl`` does."""
    from misata.ddl import _apply_check
    from misata.schema import Column

    if not rule:
        return col
    if col.type == "foreign_key":
        report.untranslate(f"{where}.{col.name}", "a rule on a foreign key",
                           "its values are drawn from the parent's keys")
        return col
    if col.type == "categorical":
        return _narrowed(col, rule, where, report)
    if ("min" in rule or "max" in rule) and col.type not in ("int", "float"):
        col = Column(name=col.name, type="float", nullable=col.nullable, unique=col.unique,
                     description=col.description)
    out = _apply_check(col, rule)
    out.description = col.description
    return out


def _narrowed(col: "Column", rule: Dict[str, Any], where: str,
              report: ContractReport) -> "Column":
    """A categorical column limited to the values both its list and the rule allow."""
    declared = list((col.distribution_params or {}).get("choices") or [])
    allowed = {str(v) for v in rule.get("choices") or []}
    kept = [v for v in declared if str(v) in allowed]
    if not allowed or not kept:
        report.untranslate(f"{where}.{col.name}", "a rule on a categorical column",
                           "no accepted value satisfies it" if allowed
                           else "only a list of values narrows a categorical column")
        return col
    col.distribution_params = {**(col.distribution_params or {}), "choices": kept}
    return col


def _table_names(chosen: List[DbtEntitySpec], report: ContractReport,
                 reserved: Iterable[str] = ()) -> Dict[str, str]:
    """A table name per relation key: the seed's name, or the source's identifier.

    A source table whose identifier collides with another generated table or
    with a ``reserved`` name (the project's models) is named
    ``<source_name>__<table>``, and still lands at its identifier.
    """
    taken = {e.name for e in chosen if e.resource_type != "source"} | set(reserved)
    names: Dict[str, str] = {}
    for entity in chosen:
        name = entity.name
        if entity.resource_type == "source":
            name = entity.identifier or entity.name
            if name in taken:
                name = f"{entity.source_name}__{entity.name}"
            report.placements[name] = SourcePlacement(
                source_name=str(entity.source_name), name=entity.name,
                schema=entity.schema, identifier=entity.identifier or entity.name,
                database=entity.database)
        taken.add(name)
        names[entity.key] = name
        report.relations[name] = entity.key
    return names


def _choose(entities: List[DbtEntitySpec], target: str,
            relations: Optional[Iterable[str]]) -> List[DbtEntitySpec]:
    if relations is not None:
        wanted = set(relations)
        chosen = [e for e in entities if e.key in wanted or e.unique_id in wanted]
    elif target in ("models", "all"):
        raise ValueError(
            "Models are never generated: dbt builds them from the project's seeds and "
            "sources, so Misata generates those. Use target='auto', 'seeds' or 'sources'.")
    else:
        kinds = {"auto": RAW_RESOURCE_TYPES, "seeds": ("seed",), "sources": ("source",)}
        if target not in kinds:
            raise ValueError(f"target must be one of {sorted(kinds)}, not {target!r}")
        chosen = [e for e in entities if e.resource_type in kinds[target] and not e.from_package]
    merged: Dict[str, DbtEntitySpec] = {}
    for entity in chosen:
        if entity.key in merged:
            known = {c.name for c in merged[entity.key].columns}
            merged[entity.key].columns.extend(c for c in entity.columns if c.name not in known)
        else:
            merged[entity.key] = entity
    return list(merged.values())


def _ensure_parent_keys(tables: List["Table"], columns: Dict[str, List["Column"]],
                        relationships: List["Relationship"]) -> None:
    """A parent key a relationship names exists on the parent, unique."""
    from misata.schema import Column

    for rel in relationships:
        parent_cols = columns.get(rel.parent_table)
        if parent_cols is None or rel.parent_key in {c.name for c in parent_cols}:
            continue
        parent_cols.append(Column(name=rel.parent_key, type="int", unique=True, nullable=False))
        for t in tables:
            if t.name == rel.parent_table:
                t.columns.append(rel.parent_key)


def build_schema_from_dbt(
    entities: List[DbtEntitySpec],
    *,
    project_name: str = "dbt project",
    rows: int = 200,
    seed: int = 42,
    target: str = "auto",
    relations: Optional[Iterable[str]] = None,
) -> Tuple["SchemaConfig", ContractReport]:
    """Translate parsed dbt entities into a generatable schema.

    Args:
        entities:     From :func:`parse_dbt_properties` or :func:`parse_manifest`.
        project_name: Names the schema.
        rows:         Rows per generated table.
        seed:         Random seed.
        target:       ``"auto"`` (seeds and sources), ``"seeds"`` or ``"sources"``.
                      Models are never generated, so ``"models"`` is refused.
        relations:    Generate exactly these relation keys or unique ids instead,
                      models included: a unit test's mocked inputs.

    Returns:
        ``(schema, report)``.
    """
    from misata.schema import SchemaConfig

    report = ContractReport(entities=entities)
    chosen = _choose(entities, target, relations)
    reserved = {e.name for e in entities if e.resource_type != "source"} - {e.name for e in chosen}
    translator = _Translator(chosen, report, rows, reserved)
    tables, columns = [], {}
    for entity in chosen:
        built = translator.table(entity)
        if built is not None:
            tables.append(built[0])
            columns[built[0].name] = built[1]
    relationships = translator.relationships
    _ensure_parent_keys(tables, columns, relationships)
    built_names = {t.name for t in tables}
    relationships = [r for r in relationships
                     if r.parent_table in built_names and r.child_table in built_names]
    report.targets = sorted(built_names)
    schema = SchemaConfig(
        name=f"{project_name} seeds",
        description="Generated by misata from the dbt project's declared contract",
        tables=tables, columns=columns, relationships=relationships, seed=seed,
    )
    return schema, report


def apply_date_only_columns(tables: Dict[str, Any], report: ContractReport) -> None:
    """Write the columns dbt declares as plain dates without a time part (in place)."""
    import pandas as pd

    for table_name, column_name in report.date_only_columns:
        df = tables.get(table_name)
        if df is not None and column_name in df.columns:
            df[column_name] = pd.to_datetime(df[column_name], errors="coerce").dt.strftime("%Y-%m-%d")


# --------------------------------------------------------------------------- #
# One call: a project directory to a schema
# --------------------------------------------------------------------------- #


def _stale_manifest(project: DbtProjectInfo, manifest_path: Path) -> Optional[str]:
    built = manifest_path.stat().st_mtime
    newer = [p for p in _yaml_files(project) if p.stat().st_mtime > built]
    if not newer:
        return None
    return (f"target/manifest.json is older than {newer[0].relative_to(project.project_root)}; "
            "run `dbt parse` to refresh it, or the contract read may be out of date.")


def _entities_for(project: DbtProjectInfo, manifest: Optional[Path],
                  use_manifest: bool) -> Tuple[List[DbtEntitySpec], ContractReport]:
    report = ContractReport()
    default = project.project_root / "target" / "manifest.json"
    path = manifest or (default if use_manifest and default.is_file() else None)
    if path is None:
        entities, report.yml_files_read = parse_dbt_properties(project)
        return entities, report
    report.source = "manifest"
    entities = parse_manifest(load_manifest(path), load_catalog(path))
    stale = _stale_manifest(project, path)
    if stale:
        report.warnings.append(stale)
    return entities, report


def read_project(
    project_dir: Optional[Union[str, Path]] = None,
    *,
    rows: int = 200,
    seed: int = 42,
    manifest: Optional[Path] = None,
    use_manifest: bool = True,
    target: str = "auto",
) -> Tuple["SchemaConfig", ContractReport]:
    """Detect a dbt project, read its contract and translate it into a schema.

    The manifest is read when ``manifest`` names one, or when the project has
    ``target/manifest.json`` and ``use_manifest`` is true; the properties YAML
    otherwise.

    Raises:
        FileNotFoundError: No ``dbt_project.yml`` at or above ``project_dir``.
        ValueError: The project declares no seed or source columns to generate.
        ManifestError: ``manifest`` is not a readable dbt manifest.
    """
    project = detect_dbt_project(Path(project_dir) if project_dir is not None else None)
    if project is None:
        raise FileNotFoundError(f"No dbt_project.yml found at or above {project_dir or Path.cwd()}")
    entities, read = _entities_for(project, manifest, use_manifest)
    if not any(e.columns for e in entities if e.resource_type in RAW_RESOURCE_TYPES):
        raise ValueError(
            f"dbt project '{project.project_name}' declares no columns on its seeds or "
            f"sources, so there is nothing to generate: dbt builds models from those raw "
            f"tables. Declare the raw tables under `sources:` (or `seeds:`) with their "
            f"columns and tests, or use `misata dbt-seed --story ...` instead.")
    schema, report = build_schema_from_dbt(entities, project_name=project.project_name,
                                           rows=rows, seed=seed, target=target)
    report.source, report.yml_files_read = read.source, read.yml_files_read
    report.warnings = read.warnings + report.warnings
    return schema, report
