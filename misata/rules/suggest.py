"""Proposing rule bindings from the column names and types of a dataset.

Every role of a shipped rule carries ``hints``: regular expressions over the
names it usually goes by. A binding is proposed for a rule only when each of
its table and column roles matches exactly one candidate (a name that matches
a hint as a whole, ignoring case, with a compatible type) and each join role
resolves to exactly one pair of keys. An ambiguous or missing role yields no
suggestion for that rule, never a guess.

A suggestion is a plain ``RuleBinding`` with its parameters left at their
defaults. Nothing here certifies anything: a rule is checked or attested only
once its binding is written into a schema or a bindings file.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from misata.rules.loader import builtin_packs
from misata.rules.model import ColumnType, RoleSpec, Rule, RuleError
from misata.rules.render import render
from misata.schema import JoinBinding, RuleBinding

__all__ = ["suggest_bindings", "suggest_from_path"]

#: The column types each declared role type accepts. ``any`` accepts every type;
#: a column whose type is unknown (``any``) satisfies only an ``any`` role.
_ACCEPTS: dict[str, frozenset[str]] = {
    "numeric": frozenset({"numeric", "integer"}),
    "integer": frozenset({"integer"}),
    "temporal": frozenset({"temporal"}),
    "string": frozenset({"string"}),
    "boolean": frozenset({"boolean"}),
    "time": frozenset({"numeric", "integer", "temporal"}),
}

#: Misata schema column types as ``ColumnType``.
_SCHEMA_TYPES: dict[str, ColumnType] = {
    "int": "integer", "float": "numeric", "date": "temporal", "time": "temporal",
    "datetime": "temporal", "categorical": "string", "text": "string", "boolean": "boolean",
}

_INTEGER_TYPES = frozenset({"TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT",
                            "USMALLINT", "UINTEGER", "UBIGINT", "UHUGEINT"})
_NUMERIC_TYPES = frozenset({"FLOAT", "DOUBLE", "REAL"})
_TEMPORAL_TYPES = frozenset({"DATE", "TIMESTAMP", "TIMESTAMP_S", "TIMESTAMP_MS", "TIMESTAMP_NS",
                             "TIMESTAMP WITH TIME ZONE"})

#: Hints that match every name; they can complete a binding but never start one.
_CATCH_ALL = frozenset({".*", ".+"})

Columns = Mapping[str, Sequence[tuple[str, str]]]
Relationship = tuple[str, str, str, str]


def _compatible(role: RoleSpec, column_type: str) -> bool:
    """Whether a column of ``column_type`` can fill a role declared as ``role.type``."""
    return role.type == "any" or column_type in _ACCEPTS[role.type]


def _hinted(names: Sequence[str], role: RoleSpec) -> list[str]:
    """The ``names`` that match one of the role's hints as a whole, ignoring case."""
    patterns = [re.compile(hint, re.IGNORECASE) for hint in role.hints]
    return [name for name in names if any(p.fullmatch(name) for p in patterns)]


def _is_anchored(rule: Rule, values: Mapping[str, str]) -> bool:
    """Whether some bound table or column matches a hint more specific than a catch-all."""
    for name, value in values.items():
        hints = (hint for hint in rule.roles[name].hints if hint not in _CATCH_ALL)
        if any(re.fullmatch(hint, value, re.IGNORECASE) for hint in hints):
            return True
    return False


def _only(candidates: Sequence[str]) -> str | None:
    """The one candidate, or None when there is none or more than one."""
    return candidates[0] if len(candidates) == 1 else None


def _table_for(tables: Columns, role: RoleSpec) -> str | None:
    """The one table whose name matches the table role's hints."""
    return _only(_hinted(sorted(tables, key=lambda name: (name.lower(), name)), role))


def _column_for(columns: Sequence[tuple[str, str]], role: RoleSpec) -> str | None:
    """The one column of the table that matches the column role's hints and type."""
    fitting = [name for name, column_type in columns if _compatible(role, column_type)]
    return _only(_hinted(fitting, role))


def _pairs(relationships: Sequence[Relationship], left: str, right: str) -> list[tuple[str, str]]:
    """The distinct ``(left column, right column)`` pairs the relationships declare.

    A relationship counts in either direction; one that references its own
    table reads child to parent.
    """
    pairs: list[tuple[str, str]] = []
    for parent, parent_key, child, child_key in relationships:
        if (child, parent) == (left, right):
            pairs.append((child_key, parent_key))
        elif (parent, child) == (left, right):
            pairs.append((parent_key, child_key))
    return list(dict.fromkeys(pairs))


def _shared_names(tables: Columns, left: str, right: str) -> list[tuple[str, str]]:
    """The column names the two tables have in common, ignoring case, as key pairs."""
    right_names = {name.lower(): name for name, _ in tables[right]}
    return [(name, right_names[name.lower()]) for name, _ in tables[left]
            if name.lower() in right_names]


def _join_for(tables: Columns, relationships: Sequence[Relationship], left: str,
              right: str) -> JoinBinding | None:
    """The one join the declared relationships give, else the one shared column name."""
    pairs = _pairs(relationships, left, right)
    if not pairs and left != right:
        pairs = _shared_names(tables, left, right)
    return JoinBinding(keys=pairs) if len(pairs) == 1 else None


def _table_roles(rule: Rule, tables: Columns) -> dict[str, str] | None:
    """Each table role's one matching table, or None when any role is unmatched or ambiguous."""
    bound: dict[str, str] = {}
    for name, spec in rule.roles.items():
        if spec.kind == "table":
            table = _table_for(tables, spec)
            if table is None:
                return None
            bound[name] = table
    return bound


def _column_roles(rule: Rule, tables: Columns, bound: dict[str, str]) -> dict[str, str] | None:
    """Each column role's one matching column; None when any is unmatched, ambiguous or reused."""
    found: dict[str, str] = {}
    taken: set[tuple[str, str]] = set()
    for name, spec in rule.roles.items():
        if spec.kind != "column":
            continue
        table = bound[str(spec.table)]
        column = _column_for(tables[table], spec)
        if column is None or (table, column) in taken:
            return None
        taken.add((table, column))
        found[name] = column
    return found


def _suggest(rule: Rule, tables: Columns, relationships: Sequence[Relationship]
             ) -> RuleBinding | None:
    """The binding for ``rule`` when every role resolves to exactly one name, else None."""
    named = _table_roles(rule, tables)
    columns = _column_roles(rule, tables, named) if named is not None else None
    if named is None or columns is None or not _is_anchored(rule, {**named, **columns}):
        return None
    roles: dict[str, str | JoinBinding] = {}
    for name, spec in rule.roles.items():
        if spec.kind == "join":
            join = _join_for(tables, relationships, named[str(spec.from_)], named[str(spec.to)])
            if join is None:
                return None
            roles[name] = join
        else:
            roles[name] = named[name] if spec.kind == "table" else columns[name]
    binding = RuleBinding(rule=rule.id, roles=roles)
    try:
        render(rule, binding)
    except RuleError:
        return None
    return binding


def suggest_bindings(tables: Columns, relationships: Sequence[Relationship] = ()
                     ) -> list[RuleBinding]:
    """Bindings of the shipped rules that fit ``tables``, in pack and rule order.

    Args:
        tables: Each table's ``(column, type)`` pairs, types being ``ColumnType``
            values.
        relationships: ``(parent_table, parent_key, child_table, child_key)``
            tuples that name join keys; a join role with none between its two
            tables falls back to the one column name the tables share.

    A rule is bound only when each table and column role matches exactly one
    candidate by a case-insensitive whole-name match of its ``hints`` and a
    compatible type, and each join role resolves to exactly one key pair.
    At least one role must match a hint more specific than ``.*``: a
    catch-all hint completes a binding but cannot start one. Parameters are
    left at their defaults.
    """
    suggestions = (_suggest(rule, tables, relationships)
                   for pack in builtin_packs().values() for rule in pack.rules)
    return [binding for binding in suggestions if binding is not None]


def _schema_tables(path: Path) -> tuple[Columns, list[Relationship]]:
    """The tables and relationships of the schema file at ``path``."""
    from misata.yaml_schema import load_schema_file

    try:
        schema = load_schema_file(path)
    except ValueError as exc:
        raise RuleError(f"{path}: {exc}") from exc
    tables = {table.name: [(column.name, _SCHEMA_TYPES.get(column.type, "any"))
                           for column in schema.columns.get(table.name, [])]
              for table in schema.tables}
    relationships = [(rel.parent_table, rel.parent_key, rel.child_table, rel.child_key)
                     for rel in schema.relationships]
    return tables, relationships


def _column_type(duckdb_type: str) -> ColumnType:
    """``duckdb_type`` as a ``ColumnType``."""
    name = duckdb_type.upper()
    if name in _INTEGER_TYPES:
        return "integer"
    if name in _NUMERIC_TYPES or name.startswith("DECIMAL"):
        return "numeric"
    if name in _TEMPORAL_TYPES:
        return "temporal"
    if name == "BOOLEAN":
        return "boolean"
    return "string" if name == "VARCHAR" else "any"


def _folder_tables(directory: Path) -> dict[str, list[tuple[str, str]]]:
    """Each table of a data folder with its columns, typed as DuckDB reads them."""
    import duckdb

    from misata.attestation import _table_sources, available_tables
    from misata.attestation_verify import connect
    from misata.sqlutil import quote_ident

    names = available_tables(directory)
    subjects = [{"name": path.relative_to(directory).as_posix(), "annotations": {"tables": held}}
                for path, held in _table_sources(directory, names)]
    try:
        con = connect(directory, subjects)
        try:
            return {name: [(str(row[0]), _column_type(str(row[1])))
                           for row in con.execute(
                               f"DESCRIBE SELECT * FROM {quote_ident(name)}").fetchall()]
                    for name in names}
        finally:
            con.close()
    except duckdb.Error as exc:
        raise RuleError(f"cannot read the data in {directory}: {exc}") from exc


def suggest_from_path(path: str | Path) -> list[RuleBinding]:
    """Bindings that fit a schema file or a data folder.

    A schema file (``misata.yaml``, a serialised schema, or DDL) supplies its
    tables, column types and relationships; a data folder is read by DuckDB
    and supplies each table's columns as it types them, with no
    relationships.

    Raises:
        RuleError: the path is neither, or its data or schema cannot be read.
    """
    path = Path(path)
    if path.is_dir():
        return suggest_bindings(_folder_tables(path))
    if not path.is_file():
        raise RuleError(f"{path}: no such schema file or data folder")
    tables, relationships = _schema_tables(path)
    return suggest_bindings(tables, relationships)
