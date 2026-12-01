"""Rendering a rule bound to a dataset into the SQL that checks it.

A rule's SQL names roles in braces. Binding maps each role to a table, a
column or the column pairs of a join; rendering replaces every placeholder in
one pass, with every bound name quoted by ``quote_ident`` and every parameter
value either a ``quote_literal`` string, a finite number or a whitelisted
interval. Nothing a binding supplies reaches the SQL as raw text, so a hostile
table name or parameter cannot change what a query does.

A table placeholder declares its table under the role's name
(``main."employees" AS "manager"``), and qualified and join placeholders
refer to tables through those aliases. Two roles bound to one table, such as
an employee and their manager, therefore render as an unambiguous self-join.
Every bound table is read through the ``main`` schema, where each connection
that runs rules holds its tables and views, so a common table expression a
rule's SQL defines, such as ``flows``, never shadows a bound table of the same
name.

A column role with a declared type (for a ``time`` role, the type its window
makes it) reads its column through ``TRY_CAST`` to that type, inside the
table placeholder (``(SELECT * REPLACE (TRY_CAST("c" AS DOUBLE) AS "c")
FROM "t") AS "role"``). A rule therefore compares typed values whatever
the file format, such as a CSV column with no values, which a reader types
as text. Column names are kept, so queries that select columns or ``*`` are
unchanged. A stored value that is not blank yet does not convert would read
as null and escape the rule, so the violation and exercised counts each add
the number of such values.
"""

from __future__ import annotations

import math
import numbers
import operator
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

from misata.attestation_verify import typed_source
from misata.rules.model import (
    APPLIES_WHEN,
    PLACEHOLDER,
    UNCONVERTED,
    ColumnType,
    ParamKind,
    Rule,
    RuleError,
    placeholder_problems,
    reference_problems,
)
from misata.schema import JoinBinding, RuleBinding
from misata.sqlutil import quote_ident, quote_literal

__all__ = ["CAST_TYPES", "PLACEHOLDER", "TABLE_SCHEMA", "Conversion", "RenderedRule", "certified",
           "param_value", "placeholder_problems", "render", "table_ref"]

#: The DuckDB type a column of each declared role type is read as; ``any`` is read as stored.
CAST_TYPES: dict[ColumnType, str] = {
    "numeric": "DOUBLE",
    "integer": "BIGINT",
    "temporal": "TIMESTAMP",
    "string": "VARCHAR",
    "boolean": "BOOLEAN",
}

# Every placeholder, found in one pass so that text a substitution produces,
# such as a quoted name holding braces, is never read as another placeholder.
_TOKEN = re.compile(f"{UNCONVERTED.pattern}|{PLACEHOLDER.pattern}")

#: The schema every bound table is read from: DuckDB resolves ``main.<name>`` to
#: a table or view of the database or to a registered frame, never to a CTE.
TABLE_SCHEMA = "main"


@dataclass(frozen=True)
class RenderedRule:
    """A rule bound to concrete tables, with the SQL that checks it.

    ``table`` is the table bound to the rule's subject role; ``tables`` and
    ``columns`` list every table and ``(table, column)`` the binding names, in
    role order, so a caller can tell whether the data has them before running
    anything. ``invariant_id`` is the name the rule is certified under.
    ``conversions`` lists the typed bound columns; the violation and exercised
    counts include their stored values that do not convert.
    """

    rule: Rule
    binding: RuleBinding
    table: str
    tables: Tuple[str, ...]
    columns: Tuple[Tuple[str, str], ...]
    violations_sql: str
    exercised_sql: str
    examples_sql: Optional[str]
    invariant_id: str
    conversions: tuple[Conversion, ...] = ()


def _number(value: Any) -> str:
    """A finite number as a SQL literal; negative values are parenthesised.

    Booleans, Python's or NumPy's, are not numbers here, although older NumPy
    releases let ``operator.index`` read a NumPy boolean as 0 or 1. Integers of
    any type (``operator.index``) keep their exact value and other
    reals go through ``float``. A leading minus sign written straight after a
    ``-`` in the rule's SQL would open a ``--`` comment, so a negative literal,
    ``-0.0`` included, is always rendered as ``(-n)``.
    """
    if isinstance(value, (bool, np.bool_)):
        raise ValueError(f"{value!r} is not a number")
    try:
        text = repr(operator.index(value))
    except TypeError:
        if not isinstance(value, numbers.Real):
            raise ValueError(f"{value!r} is not a number") from None
        number = float(value)
        if not math.isfinite(number):
            raise ValueError(f"{value!r} is not a finite number") from None
        text = repr(number)
    return f"({text})" if text.startswith("-") else text


def _string(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{value!r} is not a string")
    return quote_literal(value)


def _string_list(value: Any) -> str:
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError(f"{value!r} is not a non-empty list of strings")
    return ", ".join(_string(item) for item in value)


def _window(value: Any) -> str:
    """A window as window labels write it: a duration's interval, else a number, never negative."""
    from misata.windowlabels import duration_sql

    if isinstance(value, str):
        return duration_sql(value)
    literal = _number(value)
    if float(value) < 0:
        raise ValueError(f"{value!r} is negative; a window reaches ahead, so it is zero or more")
    return literal


_PARAM_RENDERERS: Dict[ParamKind, Callable[[Any], str]] = {
    "string": _string,
    "string_list": _string_list,
    "number": _number,
    "window": _window,
}


def _check_param_names(rule: Rule, binding: RuleBinding) -> None:
    unknown = sorted(set(binding.params) - set(rule.params))
    if unknown:
        raise RuleError(f"rule {rule.key}: the binding sets undeclared params {unknown}")


def _param(rule: Rule, binding: RuleBinding, name: str) -> Tuple[Any, str]:
    """The value ``binding`` gives param ``name`` (else its default), and its SQL literal."""
    spec = rule.params[name]
    value = binding.params.get(name, spec.default)
    if value is None:
        raise RuleError(f"rule {rule.key}: param {name!r} has no value and no default")
    refusal = spec.refusal(value)
    if refusal:
        raise RuleError(f"rule {rule.key}: param {name!r}: {refusal}")
    try:
        return value, _PARAM_RENDERERS[spec.kind](value)
    except ValueError as exc:
        raise RuleError(f"rule {rule.key}: {spec.kind} param {name!r}: {exc}") from exc


def param_value(rule: Rule, binding: RuleBinding, name: str) -> Any:
    """The value of param ``name`` under ``binding``, held to the checks rendering applies.

    The value is the binding's, else the param's default, and must be one of
    its ``choices`` and of its declared kind, exactly as when it is rendered
    into SQL, so a declaration built from it carries no value the rule's SQL
    would refuse.

    Raises:
        RuleError: naming the rule and param, when the binding sets a param
            the rule does not declare, ``name`` is not declared, or the value
            is missing, outside the choices or of the wrong kind.
    """
    _check_param_names(rule, binding)
    if name not in rule.params:
        raise RuleError(f"rule {rule.key}: param {name!r} is not declared")
    return _param(rule, binding, name)[0]


def _render_params(rule: Rule, binding: RuleBinding) -> Dict[str, str]:
    _check_param_names(rule, binding)
    return {name: _param(rule, binding, name)[1] for name in rule.params}


def _ident(rule: Rule, role: str, name: str) -> str:
    try:
        return quote_ident(name)
    except ValueError as exc:
        raise RuleError(f"rule {rule.key}: role {role!r}: {exc}") from exc


def _check_binding(rule: Rule, binding: RuleBinding) -> None:
    """Refuse a binding for another rule or version, or one whose roles do not fit."""
    if binding.rule != rule.id:
        raise RuleError(f"a binding for rule {binding.rule!r} cannot render rule {rule.key}")
    if binding.version is not None and binding.version != rule.version:
        raise RuleError(f"rule {rule.key}: the binding asks for version {binding.version}")
    problems = reference_problems(rule)
    if problems:
        raise RuleError(f"rule {rule.key}: " + "; ".join(problems))
    missing = [name for name in rule.roles if name not in binding.roles]
    unknown = sorted(set(binding.roles) - set(rule.roles))
    if missing:
        raise RuleError(f"rule {rule.key}: the binding does not bind roles {missing}")
    if unknown:
        raise RuleError(f"rule {rule.key}: the binding binds undeclared roles {unknown}")
    for role, spec in rule.roles.items():
        value = binding.roles[role]
        if (spec.kind == "join") != isinstance(value, JoinBinding):
            wanted = "join column pairs" if spec.kind == "join" else "a name"
            got = "join column pairs" if isinstance(value, JoinBinding) else repr(value)
            raise RuleError(f"rule {rule.key}: {spec.kind} role {role!r} binds {wanted}, "
                            f"got {got}")


def table_ref(table: str) -> str:
    """``table`` as SQL read from its schema, so no common table expression can shadow it."""
    return f"{TABLE_SCHEMA}.{quote_ident(table)}"


def _join_sql(rule: Rule, role: str, join: JoinBinding) -> str:
    spec = rule.roles[role]
    left_alias, right_alias = quote_ident(str(spec.from_)), quote_ident(str(spec.to))
    return " AND ".join(f"{left_alias}.{_ident(rule, role, left)} = "
                        f"{right_alias}.{_ident(rule, role, right)}"
                        for left, right in join.keys)


def _typed_columns(rule: Rule, binding: RuleBinding, table_role: str) -> dict[str, str]:
    """Each column a typed column role of ``table_role`` binds, with the type it is read as.

    A ``time`` role is read as the type its window makes it. When two roles
    bind one column, the first role's type is kept.
    """
    typed: dict[str, str] = {}
    for role, spec in rule.roles.items():
        column = binding.roles.get(role)
        if spec.kind != "column" or spec.table != table_role or not isinstance(column, str):
            continue
        column_type = rule.column_type(role, binding.params)
        if column_type in CAST_TYPES:
            typed.setdefault(column, CAST_TYPES[column_type])
    return typed


def _finite_columns(rule: Rule, binding: RuleBinding, table_role: str) -> frozenset[str]:
    """The columns of ``table_role`` bound by a ``finite`` role."""
    return frozenset(
        column for role, spec in rule.roles.items()
        if spec.finite and spec.table == table_role
        and isinstance(column := binding.roles.get(role), str))


def _table_sql(rule: Rule, binding: RuleBinding, role: str, table: str) -> tuple[str, str]:
    """The bound table under the role name, and its unconverted rows under the same name.

    Typed columns read as their declared types. A table with no typed column
    renders as itself, read from ``main`` and aliased to the role name.
    A row holding a value that does not convert is left out of the table:
    the conversion count already counts it, once. The second form holds
    exactly those rows, typed the same way, for ``{unconverted:role}``; it is
    empty when no column can fail to convert.
    """
    quoted = f"{TABLE_SCHEMA}.{_ident(rule, role, table)}"
    alias = quote_ident(role)
    typed = _typed_columns(rule, binding, role)
    finite = _finite_columns(rule, binding, role)
    checked = [Conversion(table, column, sql_type, column in finite)
               for column, sql_type in typed.items() if sql_type != CAST_TYPES["string"]]
    if not checked:
        whole = f"{quoted} AS {alias}"
        if typed:
            whole = f"{typed_source(quoted, typed, finite=finite)} AS {alias}"
        return whole, f"(SELECT * FROM {quoted} WHERE FALSE) AS {alias}"
    failing = _any_unconverted(checked)

    def rows(where: str) -> str:
        source = f"(SELECT * FROM {quoted} WHERE {where})"
        return f"{typed_source(source, typed, finite=finite)} AS {alias}"

    return rows(f"NOT ({failing})"), rows(failing)


@dataclass(frozen=True)
class Conversion:
    """A bound column read as a declared type, and the SQL finding values that do not convert.

    A stored value that is neither null nor blank and does not convert to
    ``sql_type`` reads as null under the rule, so the rule would never see
    it. Each such value counts as a violation of the rule instead.
    """

    table: str
    column: str
    sql_type: str
    finite: bool = False

    @property
    def predicate(self) -> str:
        """SQL true on a stored row whose value is neither null nor blank and does not convert."""
        column = quote_ident(self.column)
        typed = f"TRY_CAST({column} AS {self.sql_type})"
        failing = f"{typed} IS NULL" + (f" OR NOT isfinite({typed})" if self.finite else "")
        return (f"{column} IS NOT NULL AND TRIM(CAST({column} AS VARCHAR)) <> '' "
                f"AND ({failing})")

    def _unconverted(self) -> str:
        return f"FROM {table_ref(self.table)} WHERE {self.predicate}"

    @property
    def count_sql(self) -> str:
        """SQL counting the stored values that do not convert."""
        return f"SELECT COUNT(*) {self._unconverted()}"

    @property
    def rows_sql(self) -> str:
        """SQL selecting the rows, as stored, whose value does not convert."""
        return f"SELECT * {self._unconverted()}"

    def reason(self, count: int) -> str:
        """``count`` such values, said as ``2 values of t.c are not DOUBLE``."""
        values = "1 value" if count == 1 else f"{count} values"
        verb = "is" if count == 1 else "are"
        kind = f"finite {self.sql_type}" if self.finite else self.sql_type
        return f"{values} of {self.table}.{self.column} {verb} not {kind}"


def _conversions(rule: Rule, binding: RuleBinding, tables: dict[str, str]
                 ) -> tuple[Conversion, ...]:
    """Every typed bound column whose stored values may fail to convert, once each."""
    found = [Conversion(tables[role], column, sql_type, column in finite)
             for role in tables
             for finite in [_finite_columns(rule, binding, role)]
             for column, sql_type in _typed_columns(rule, binding, role).items()
             if sql_type != CAST_TYPES["string"]]
    return _unique(found)


def _any_unconverted(conversions: list[Conversion]) -> str:
    return " OR ".join(f"({conversion.predicate})" for conversion in conversions)


def _with_conversions(sql: str, conversions: tuple[Conversion, ...]) -> str:
    """``sql``'s count plus the stored rows holding a value of ``conversions`` that fails.

    Each such row is counted once, however many of its values fail.
    """
    if not conversions:
        return sql
    by_table: dict[str, list[Conversion]] = {}
    for conversion in conversions:
        by_table.setdefault(conversion.table, []).append(conversion)
    added = " + ".join(
        f"(SELECT COUNT(*) FROM {table_ref(table)} WHERE {_any_unconverted(group)})"
        for table, group in by_table.items())
    return f"SELECT COALESCE(({sql}), 0) + {added}"


@dataclass(frozen=True)
class _BoundRoles:
    """What each role renders as, each table role's table, and every bound ``(table, column)``.

    ``sql`` maps each role to its placeholder's SQL and ``unconverted`` each
    table role to its ``{unconverted:role}`` SQL.
    """

    sql: dict[str, str]
    unconverted: dict[str, str]
    tables: dict[str, str]
    columns: list[tuple[str, str]]


def _bind_roles(rule: Rule, binding: RuleBinding) -> _BoundRoles:
    """Each role's SQL, each table role's bound table, and every bound ``(table, column)``.

    A table role renders as its table aliased to the role, its typed columns
    cast; a column role as the bare column; a join role as equalities
    between the two aliases.
    """
    names = {role: value for role, value in binding.roles.items() if isinstance(value, str)}
    tables = {role: names[role] for role, spec in rule.roles.items() if spec.kind == "table"}
    sql: dict[str, str] = {}
    unconverted: dict[str, str] = {}
    columns: list[tuple[str, str]] = []
    for role, spec in rule.roles.items():
        value = binding.roles[role]
        if isinstance(value, JoinBinding):
            from_table, to_table = tables[str(spec.from_)], tables[str(spec.to)]
            sql[role] = _join_sql(rule, role, value)
            for left, right in value.keys:
                columns += [(from_table, left), (to_table, right)]
        elif spec.kind == "table":
            sql[role], unconverted[role] = _table_sql(rule, binding, role, value)
        else:
            sql[role] = _ident(rule, role, value)
            columns.append((tables[str(spec.table)], value))
    return _BoundRoles(sql, unconverted, tables, columns)


def _unique(items: List[Any]) -> Tuple[Any, ...]:
    return tuple(dict.fromkeys(items))


def render(rule: Rule, binding: RuleBinding) -> RenderedRule:
    """Render ``rule`` under ``binding`` into the SQL that checks it.

    Raises ``RuleError`` naming the rule key and the role or param at fault
    when the binding is for another rule or version, leaves a role unbound,
    binds a role the rule does not declare or the wrong kind of thing, or
    gives a param a value its kind does not allow.
    """
    _check_binding(rule, binding)
    bound = _bind_roles(rule, binding)
    roles, tables, columns = bound.sql, bound.tables, bound.columns
    params = _render_params(rule, binding)

    def substitute(sql: str, applies_when: str) -> str:
        def resolve(match: re.Match[str]) -> str:
            unconverted, name, column = match.group(1, 2, 3)
            if unconverted is not None:
                return bound.unconverted[unconverted]
            if column is not None:
                return f"{quote_ident(name)}.{roles[column]}"
            if name.startswith("$"):
                return params[name[1:]]
            return applies_when if name == APPLIES_WHEN else roles[name]

        return _TOKEN.sub(resolve, sql)

    guard = f"({substitute(rule.applies_when, '')})" if rule.applies_when else "TRUE"
    subject = rule.subject_role
    exercised = rule.exercised or f"SELECT COUNT(*) FROM {{{subject}}} WHERE {{{APPLIES_WHEN}}}"
    conversions = _conversions(rule, binding, tables)
    return RenderedRule(
        rule=rule,
        binding=binding,
        table=tables[subject],
        tables=_unique(list(tables.values())),
        columns=_unique(columns),
        violations_sql=_with_conversions(substitute(rule.violations, guard), conversions),
        exercised_sql=_with_conversions(substitute(exercised, guard), conversions),
        examples_sql=substitute(rule.examples, guard) if rule.examples else None,
        invariant_id=f"rule.{rule.key}[{tables[subject]}]",
        conversions=conversions,
    )


def certified(rendered: Sequence[RenderedRule], taken: Iterable[str] = ()) -> list[RenderedRule]:
    """``rendered`` under the ids they are certified by: each repeat of an id numbered.

    The first rule bound under an id keeps it; a later one takes ``<id>#<n>``
    for the lowest ``n`` from 2 that neither an earlier rule nor ``taken``
    (the ids already in the certificate) holds. ``attest`` and ``check``
    both name rules this way, so a report and its certificate agree.
    """
    claimed = set(taken)
    out = []
    for item in rendered:
        candidate, count = item.invariant_id, 1
        while candidate in claimed:
            count += 1
            candidate = f"{item.invariant_id}#{count}"
        claimed.add(candidate)
        out.append(item if candidate == item.invariant_id
                   else replace(item, invariant_id=candidate))
    return out
