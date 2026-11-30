"""Running bound rules in DuckDB, proving them on their fixtures and validating packs.

A bound rule reaches one of three verdicts. It is ``not_exercised`` when the
data lacks a table or column the binding names, or when nothing in the data
falls under the rule, so a rule never passes on rows it never saw. Otherwise
it is ``passed`` when its violation query counts zero rows and ``failed``,
with a few of the offending rows, when it counts more.

DuckDB is imported only when a rule is run, as it is an optional dependency.
"""

from __future__ import annotations

import datetime as dt
import decimal
import math
import numbers
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Literal, Mapping, Optional, Set, Tuple

import pandas as pd
from pydantic import ValidationError

from misata.rules.model import ColumnType, Rule, RuleError, RuleFixture, RulePack
from misata.rules.render import CAST_TYPES, RenderedRule, render
from misata.schema import RuleBinding
from misata.sqlutil import quote_ident

__all__ = [
    "RuleOutcome",
    "RuleStatus",
    "connect",
    "connect_frames",
    "conversion_reason",
    "data_columns",
    "evaluate_rendered",
    "evaluate_rule",
    "missing_bindings",
    "missing_reason",
    "run_fixture",
    "violating_rows",
    "validate_pack",
]

RuleStatus = Literal["passed", "failed", "not_exercised"]
FixtureKind = Literal["positive", "negative"]
FIXTURE_KINDS: Tuple[FixtureKind, ...] = ("positive", "negative")

#: The DuckDB type a pack's dry run gives a column of each declared role type.
SQL_TYPES: Dict[ColumnType, str] = {**CAST_TYPES, "any": "VARCHAR"}

NOT_APPLICABLE = "applies to no rows"


class _ShapeError(ValueError):
    """A count query returned something other than one integer."""


@dataclass
class RuleOutcome:
    """The verdict of one bound rule on one dataset.

    ``violations`` and ``exercised`` are ``None`` when the query was not run:
    both when the data lacks a bound table or column, ``violations`` alone
    when the rule applies to no rows. ``examples`` holds a few violating rows
    of a failed rule, as column-to-value mappings.
    ``rendered.invariant_id`` is the id the rule is certified by, numbered
    when the same id is bound again.
    """

    rule_id: str
    version: int
    title: str
    statement: str
    citation: Optional[str]
    table: str
    source: str
    status: RuleStatus
    violations: Optional[int] = None
    exercised: Optional[int] = None
    reason: Optional[str] = None
    examples: List[Dict[str, Any]] = field(default_factory=list)
    rendered: Optional[RenderedRule] = None

    @property
    def key(self) -> str:
        """``id@version[table]``: the rule and the table it was checked on."""
        return f"{self.rule_id}@{self.version}[{self.table}]"

    @property
    def id(self) -> str:
        """The certificate id, ``rule.<id>@<version>[<table>]``, with ``#<n>`` on a repeat."""
        return self.rendered.invariant_id if self.rendered else f"rule.{self.key}"

    def to_dict(self) -> Dict[str, Any]:
        """The outcome as plain JSON values, with the rule's certificate id and SQL.

        ``invariant`` names the certificate's violation invariant, as the
        certificate's rule entry does: ``None`` for a rule not exercised.
        """
        return {
            "id": self.id,
            "key": self.key,
            "rule": self.rule_id,
            "version": self.version,
            "title": self.title,
            "statement": self.statement,
            "citation": self.citation,
            "table": self.table,
            "source": self.source,
            "status": self.status,
            "violations": self.violations,
            "exercised": self.exercised,
            "reason": self.reason,
            "examples": [{name: _plain(value) for name, value in row.items()}
                         for row in self.examples],
            "invariant": self.id if self.status != "not_exercised" else None,
            "sql": self.rendered.violations_sql if self.rendered else None,
        }


def _plain(value: Any) -> Any:
    """A query value as JSON: dates as ISO text, exact decimals and NaN made portable."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (dt.date, dt.datetime, dt.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return float(value) if value.is_finite() else None
    if isinstance(value, numbers.Integral):
        return int(value)
    if isinstance(value, numbers.Real):
        return _plain(float(value))
    return str(value)


def connect() -> Any:
    """An in-memory DuckDB connection whose session time zone is UTC.

    A rule that buckets zoned timestamps into days or months must give the
    same verdict on every machine, so the zone is fixed rather than taken
    from the process.
    """
    import duckdb

    con = duckdb.connect(":memory:")
    con.execute("SET TimeZone = 'UTC'")
    return con


def connect_frames(tables: Mapping[str, pd.DataFrame]) -> Any:
    """A UTC DuckDB connection (see ``connect``) with one view per table, named by its key."""
    con = connect()
    for name, frame in tables.items():
        con.register(name, frame)
    return con


def data_columns(con: Any) -> Dict[str, List[str]]:
    """Each table or view the connection holds, keyed by its lower-cased name, with its columns.

    Columns keep their stored spelling and order.
    """
    present: Dict[str, List[str]] = {}
    rows = con.execute("SELECT table_name, column_name FROM information_schema.columns "
                       "ORDER BY table_name, ordinal_position").fetchall()
    for table, column in rows:
        present.setdefault(str(table).lower(), []).append(str(column))
    return present


def missing_bindings(con: Any, rendered: RenderedRule,
                     present: Optional[Mapping[str, Sequence[str]]] = None) -> List[str]:
    """Every bound table the connection lacks, then every bound column its tables lack.

    Items read ``table t`` or ``column t.c``; the columns of a missing table
    are not listed again. Names match without regard to case, as DuckDB
    resolves identifiers. ``present`` is ``data_columns(con)`` when the
    caller already holds it.
    """
    held = data_columns(con) if present is None else present
    lowered: Dict[str, Set[str]] = {table: {column.lower() for column in columns}
                                    for table, columns in held.items()}
    missing = [f"table {table}" for table in rendered.tables if table.lower() not in lowered]
    missing += [f"column {table}.{column}" for table, column in rendered.columns
                if table.lower() in lowered and column.lower() not in lowered[table.lower()]]
    return missing


def missing_reason(missing: Sequence[str]) -> str:
    """Why a rule was not exercised on data lacking ``missing``: ``table t not found, ...``."""
    return ", ".join(f"{item} not found" for item in missing)


def _count(con: Any, sql: str, label: str) -> int:
    """Run a count query and return its single integer; an empty aggregate counts zero."""
    rows = con.execute(sql).fetchall()
    if len(rows) != 1 or len(rows[0]) != 1:
        shape = f"{len(rows)} rows of {len(rows[0]) if rows else 0} columns"
        raise _ShapeError(f"{label} returns {shape}, not one integer")
    value = rows[0][0]
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, numbers.Integral):
        raise _ShapeError(f"{label} returns {value!r}, not one integer")
    return int(value)


def _rows(con: Any, sql: str, limit: int) -> list[dict[str, Any]]:
    cursor = con.execute(f"SELECT * FROM ({sql}) ORDER BY ALL LIMIT {int(limit)}")
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def violating_rows(con: Any, rendered: RenderedRule, limit: int) -> list[dict[str, Any]]:
    """Up to ``limit`` violating rows: the rule's own, then rows holding unconverted values."""
    rows: list[dict[str, Any]] = []
    sources = [rendered.examples_sql] if rendered.examples_sql is not None else []
    sources += [conversion.rows_sql for conversion in rendered.conversions]
    for sql in sources:
        if len(rows) >= limit:
            break
        rows += _rows(con, sql, limit - len(rows))
    return rows


def conversion_reason(con: Any, rendered: RenderedRule) -> str | None:
    """How many stored values of each typed bound column do not convert, or ``None``.

    Reads as ``2 values of claims.amount_paid are not DOUBLE``, one clause per
    column with such values.
    """
    counts = [(conversion, _count(con, conversion.count_sql, "conversion"))
              for conversion in rendered.conversions]
    clauses = [conversion.reason(count) for conversion, count in counts if count]
    return ", ".join(clauses) or None


def _outcome(rule: Rule, rendered: RenderedRule, status: RuleStatus, **found: Any) -> RuleOutcome:
    return RuleOutcome(rule_id=rule.id, version=rule.version, title=rule.title,
                       statement=rule.statement.strip(), citation=rule.citation,
                       table=rendered.table, source=rendered.binding.source, status=status,
                       rendered=rendered, **found)


def evaluate_rule(con: Any, rule: Rule, binding: RuleBinding, *, examples: int = 5) -> RuleOutcome:
    """Check ``rule`` under ``binding`` against the tables ``con`` holds.

    Raises ``RuleError`` when the binding does not fit the rule, or when the
    rule's count queries do not each return one integer.
    """
    return evaluate_rendered(con, render(rule, binding), examples=examples)


def evaluate_rendered(con: Any, rendered: RenderedRule, *, examples: int = 5) -> RuleOutcome:
    """Check an already rendered rule against the tables ``con`` holds; see ``evaluate_rule``."""
    rule = rendered.rule
    missing = missing_bindings(con, rendered)
    if missing:
        return _outcome(rule, rendered, "not_exercised", reason=missing_reason(missing))
    try:
        exercised = _count(con, rendered.exercised_sql, "exercised")
        if exercised == 0:
            return _outcome(rule, rendered, "not_exercised", exercised=0, reason=NOT_APPLICABLE)
        violations = _count(con, rendered.violations_sql, "violations")
    except _ShapeError as exc:
        raise RuleError(f"rule {rule.key}: {exc}") from exc
    if violations == 0:
        return _outcome(rule, rendered, "passed", violations=0, exercised=exercised)
    return _outcome(rule, rendered, "failed", violations=violations, exercised=exercised,
                    reason=conversion_reason(con, rendered),
                    examples=violating_rows(con, rendered, examples))


_CASTS: Dict[ColumnType, Callable[[pd.Series], pd.Series]] = {
    "numeric": lambda s: pd.to_numeric(s).astype("float64"),
    "integer": lambda s: pd.to_numeric(s).astype("Int64"),
    "temporal": lambda s: pd.to_datetime(s, format="ISO8601"),
    "string": lambda s: s.astype("string"),
    "boolean": lambda s: s.astype("boolean"),
}


def _bound_types(rule: Rule, fixture: RuleFixture) -> Dict[Tuple[str, str], ColumnType]:
    """The type each ``(table, column)`` the fixture's column roles bind to is read as."""
    types: Dict[Tuple[str, str], ColumnType] = {}
    for role, spec in rule.roles.items():
        table, column = fixture.roles.get(str(spec.table)), fixture.roles.get(role)
        if spec.kind == "column" and isinstance(table, str) and isinstance(column, str):
            types.setdefault((table, column), rule.column_type(role, fixture.params))
    return types


def _fixture_frames(rule: Rule, fixture: RuleFixture) -> Dict[str, pd.DataFrame]:
    """The fixture's tables, each bound column cast to its role's type.

    Temporal values are written in fixtures as ISO text and become timestamps
    here, so date comparisons in the rule run on dates rather than strings.
    A table given no rows still has its bound columns.
    """
    types = _bound_types(rule, fixture)
    frames: Dict[str, pd.DataFrame] = {}
    for name, records in fixture.tables.items():
        frame = pd.DataFrame.from_records(records)
        if frame.columns.empty:
            frame = pd.DataFrame(columns=[column for table, column in types if table == name])
        for column in frame.columns:
            cast = _CASTS.get(types.get((name, column), "any"))
            if cast is None:
                continue
            try:
                frame[column] = cast(frame[column])
            except (TypeError, ValueError) as exc:
                raise RuleError(f"rule {rule.key}: fixture column {name}.{column} does not "
                                f"hold {types[(name, column)]} values: {exc}") from exc
        frames[name] = frame
    return frames


def _fixture_binding(rule: Rule, fixture: RuleFixture) -> RuleBinding:
    try:
        binding: RuleBinding = RuleBinding.model_validate(
            {"rule": rule.id, "version": rule.version,
             "roles": fixture.roles, "params": fixture.params})
    except ValidationError as exc:
        raise RuleError(f"rule {rule.key}: the fixture's roles do not form a binding: "
                        f"{exc.errors()[0]['msg']}") from exc
    return binding


def run_fixture(rule: Rule, which: FixtureKind) -> RuleOutcome:
    """Evaluate ``rule`` on its ``positive`` or ``negative`` fixture."""
    fixture = rule.fixtures.get(which)
    if fixture is None:
        raise RuleError(f"rule {rule.key} has no {which} fixture")
    binding = _fixture_binding(rule, fixture)
    con = connect_frames(_fixture_frames(rule, fixture))
    try:
        return evaluate_rule(con, rule, binding)
    finally:
        con.close()


def _message(rule: Rule, exc: Exception) -> str:
    return str(exc).removeprefix(f"rule {rule.key}: ").strip()


def _empty_tables(rendered: RenderedRule, types: Mapping[Tuple[str, str], ColumnType]
                  ) -> List[str]:
    """``CREATE TABLE`` statements for the bound tables, with no rows and typed columns."""
    statements = []
    for table in rendered.tables:
        columns = [column for owner, column in rendered.columns if owner == table]
        if not columns:
            raise _ShapeError(f"table {table} has no bound column to declare")
        body = ", ".join(f"{quote_ident(column)} {SQL_TYPES[types.get((table, column), 'any')]}"
                         for column in columns)
        statements.append(f"CREATE TABLE {quote_ident(table)} ({body})")
    return statements


def _dry_run(rule: Rule) -> List[str]:
    """Run every query of ``rule`` on empty tables of the declared shape.

    The tables and columns are those the positive fixture binds, each column
    typed from its role, so a query that does not parse, names an unknown
    function or compares incompatible types is caught before any data is.
    """
    import duckdb

    fixture = rule.fixtures["positive"]
    try:
        rendered = render(rule, _fixture_binding(rule, fixture))
        statements = _empty_tables(rendered, _bound_types(rule, fixture))
    except (RuleError, _ShapeError) as exc:
        return [f"dry run: {_message(rule, exc)}"]
    problems = []
    with connect() as con:
        for statement in statements:
            con.execute(statement)
        for label, sql in (("violations", rendered.violations_sql),
                           ("exercised", rendered.exercised_sql)):
            try:
                _count(con, sql, label)
            except (duckdb.Error, _ShapeError) as exc:
                problems.append(f"dry run of {label}: {exc}")
        if rendered.examples_sql is not None:
            try:
                con.execute(f"SELECT * FROM ({rendered.examples_sql}) LIMIT 0")
            except duckdb.Error as exc:
                problems.append(f"dry run of examples: {exc}")
    return problems


def _fixture_problem(rule: Rule, which: FixtureKind) -> Optional[str]:
    """Why the fixture does not prove the rule, or ``None`` when it does."""
    import duckdb

    try:
        outcome = run_fixture(rule, which)
    except (RuleError, duckdb.Error) as exc:
        return f"{which} fixture: {_message(rule, exc)}"
    if outcome.status == "not_exercised":
        return f"{which} fixture is not exercised: {outcome.reason}"
    expected = rule.fixtures[which].violations
    if outcome.violations != expected:
        return (f"{which} fixture: expected {expected}, observed {outcome.violations} "
                f"violations")
    return None


def validate_pack(pack: RulePack) -> List[str]:
    """Every way a pack's rules fail to prove themselves, one line each; empty when valid.

    Each rule's queries are dry-run on empty tables typed from its roles; its
    positive fixture must apply to at least one row and break the rule on
    none; its negative fixture must break it exactly the declared number of
    times.
    """
    problems: List[str] = []
    for rule in pack.rules:
        found = _dry_run(rule)
        found += [p for p in (_fixture_problem(rule, w) for w in FIXTURE_KINDS) if p]
        problems += [f"rule {rule.key}: {problem}" for problem in found]
    return problems
