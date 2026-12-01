"""Attest that a dataset holds what its schema declared.

An attestation is a standard in-toto Statement (v1) whose subjects are the
dataset's files, each pinned by SHA-256, and whose predicate is a Misata
certificate: every invariant the schema implies, as DuckDB SQL with the
declared answer and the answer observed in the written files.

    result = misata.attest("out/", schema)
    assert result.passed

``attest`` writes three files next to the data:

    attestation.intoto.json   the Statement, ready for ``cosign attest-blob``
                              or ``actions/attest``
    attestation.dsse.json     the same Statement in an unsigned DSSE envelope
    verify.py                 a standalone checker (standard library and
                              duckdb only) that recomputes every digest and
                              reruns every invariant

The invariants come from the declarations, never from the data: outcome-curve
totals and their row plan, rate anchors, foreign keys, unique columns, ledger
identities, group shares, waterfalls, row rules, minimum children per parent,
partitioned relationships, declared graph structure, lifecycles and cascades. Expected
and observed values are written as decimal strings at a fixed precision, so
float formatting can never decide equality. ``result`` is ``PASSED`` only when
every invariant holds.

Domain rules are certified by name: those the schema binds, those its
declarations imply (a stock flow implies that each period opens at the prior
closing) and any passed with ``rules=``. Each exercised rule
adds an invariant of kind ``domain_rule`` that counts its violations and must
observe ``0``, and every bound rule adds one entry to the predicate's
optional ``rules`` list, in binding order:

    id          the certificate id, ``rule.<rule id>@<version>[<table>]``, with
                ``#<n>`` appended when the same id is bound again
    rule        the rule id, ``<pack>.<name>``
    version     the rule version the data was checked against
    title       one line naming the property
    statement   the property in full, as the rule pack states it
    citation    where the property comes from, or null
    source      how the binding arose: ``declared``, ``template`` or ``implied``
    table       the table bound to the rule's subject role
    status      ``passed``, ``failed`` or ``not_exercised``
    reason      why the rule was not exercised; for a failed rule, how many
                stored values of a typed column do not convert; else null
    invariant   the id of the rule's ``domain_rule`` invariant in
                ``invariants``, or null when the rule was not exercised
    exercised   the companion query counting the rows the rule applies to:
                an invariant object (``id``, ``kind`` ``domain_rule_exercised``,
                ``table``, ``sql``, ``expected`` ``"0"``, ``observed``,
                ``valueType`` ``integer``, ``comparator`` ``gt``, ``passed``), or
                null when the data lacks a table or column the binding names

A rule that applies to no rows is ``not_exercised``: listed, kept out of
``invariants`` and out of the verdict, because passing on no rows proves
nothing. With ``require_exercised`` the predicate also carries
``"requireExercised": true`` and any unexercised rule fails the certificate:
it adds an invariant of kind ``domain_rule_required``, id ``<rule id>.required``,
that observes ``1`` while the rule applies to no row and must observe ``0``,
so a reader that ignores ``rules`` fails the certificate too.
A certificate with no bound rule has neither key. ``verify.py`` re-runs every
invariant, re-runs each exercised rule's companion query, which must still
count at least one row, and honours ``requireExercised``.

A CSV or JSON subject whose reader would type a column otherwise than the
schema declares, as it reads a CSV column with no values as text or a text
column holding ``yes`` and ``no`` as booleans, carries
``annotations.columnTypes`` when every stored value of that column converts
to the declared type; both ``attest`` and ``verify.py`` then read it as that
type. This holds whether or not the schema binds rules. Files read as
declared, and columns holding a value that does not convert, carry no such
key and are read as detected.

Signing is left to the tools built for it; see ``docs/guides/attest.md``.
"""

from __future__ import annotations

import ast
import base64
import dataclasses
import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Sequence, Set, Tuple, Union

from pydantic import BaseModel

from misata import attestation_verify
from misata.attestation_verify import (
    PREDICATE_TYPE,
    STATEMENT_FILE,
    STATEMENT_TYPE,
    canonical_decimal,
)
from misata.errors import AttestationError
from misata.sqlutil import quote_ident, quote_literal

if TYPE_CHECKING:  # pragma: no cover
    from misata.rules.render import RenderedRule
    from misata.schema import (
        Degradation,
        Relationship,
        RuleBinding,
        SchemaConfig,
        StockFlowEntity,
        StockFlowFee,
        StockFlowIdentity,
        StockFlowSource,
    )

__all__ = [
    "DSSE_FILE",
    "PAYLOAD_TYPE",
    "PREDICATE_TYPE",
    "RULE_EXERCISED_KIND",
    "RULE_KIND",
    "RULE_REQUIRED_KIND",
    "STATEMENT_FILE",
    "AttestationError",
    "Attestation",
    "Invariant",
    "attest",
    "available_tables",
    "degradation_rewrites",
    "derive_invariants",
    "exercised_invariant",
    "required_invariant",
    "rule_invariant",
    "skipped_claims",
    "spec_reference",
    "to_odcs",
    "to_openlineage",
]

DSSE_FILE = "attestation.dsse.json"
PAYLOAD_TYPE = "application/vnd.in-toto+json"
TABLE_SUFFIXES = (".parquet", ".csv", ".jsonl")
RULE_KIND = "domain_rule"
RULE_EXERCISED_KIND = "domain_rule_exercised"
RULE_REQUIRED_KIND = "domain_rule_required"

#: One certified rule: rendered under its certificate id, its ``rules`` entry,
#: and its violation invariant as checked, or ``None`` when not exercised.
CertifiedRule = Tuple["RenderedRule", Dict[str, Any], Optional[Dict[str, Any]]]
#: Called by ``_certify`` with the open connection and every certified rule.
RuleObserver = Callable[[Any, List[CertifiedRule]], None]

PathLike = Union[str, Path]


@dataclass(frozen=True)
class Invariant:
    """One declared property of the data, as SQL with the answer it must give."""

    id: str
    kind: str
    sql: str
    expected: str
    value_type: str  # "decimal" | "integer" | "boolean" | "string"
    table: str = ""
    comparator: str = "eq"  # "eq" | "within_tolerance" | "gt"
    #: Relative tolerance as a decimal string, for ``within_tolerance`` only.
    tolerance: Optional[str] = None

    def to_predicate(self, observed: str, passed: bool) -> Dict[str, Any]:
        predicate = {
            "id": self.id,
            "kind": self.kind,
            "table": self.table,
            "sql": self.sql,
            "expected": self.expected,
            "observed": observed,
            "valueType": self.value_type,
            "comparator": self.comparator,
            "passed": passed,
        }
        if self.tolerance is not None:
            predicate["tolerance"] = self.tolerance
        return predicate


@dataclass
class Attestation:
    """The outcome of :func:`attest`."""

    directory: Path
    statement: Dict[str, Any]
    files: Dict[str, Path] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return bool(self.statement["predicate"]["result"] == "PASSED")

    @property
    def invariants(self) -> List[Dict[str, Any]]:
        return list(self.statement["predicate"]["invariants"])

    @property
    def failures(self) -> List[Dict[str, Any]]:
        return [i for i in self.invariants if not i["passed"]]

    @property
    def rules(self) -> List[Dict[str, Any]]:
        """The certificate's bound domain rules, in binding order; empty when none were bound."""
        return list(self.statement["predicate"].get("rules", []))

    @property
    def not_exercised(self) -> List[Dict[str, Any]]:
        """The bound rules that applied to no row of the data."""
        return [rule for rule in self.rules if rule["status"] == "not_exercised"]

    @property
    def skipped(self) -> List[Dict[str, Any]]:
        """The declared guarantees left out of the certificate, each with its reason."""
        return list(self.statement["predicate"].get("skipped", []))

    def summary(self) -> str:
        invariants = self.invariants
        held = len(invariants) - len(self.failures)
        lines = [
            f"Attestation: {self.directory}",
            f"  result: {self.statement['predicate']['result']}",
            f"  files pinned: {len(self.statement['subject'])}",
            f"  invariants held: {held} of {len(invariants)}",
        ]
        rules = self.rules
        if rules:
            counts = {status: sum(1 for rule in rules if rule["status"] == status)
                      for status in ("passed", "failed", "not_exercised")}
            lines.append(f"  rules: {counts['passed']} passed, {counts['failed']} failed, "
                         f"{counts['not_exercised']} not exercised")
        for failure in self.failures:
            lines.append(f"  FAIL {failure['id']}: expected {failure['expected']}, "
                         f"observed {failure['observed']}")
        label = "FAIL" if self.statement["predicate"].get("requireExercised") else "warn"
        for rule in self.not_exercised:
            lines.append(f"  {label} {rule['id']}: not exercised ({rule['reason']})")
        for claim in self.skipped:
            lines.append(f"  skip {claim['id']}: {claim['reason']}")
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Invariants: derived from the declarations alone
# --------------------------------------------------------------------------- #

_VALUE_TYPES = {"number": "decimal", "integer": "integer", "string": "string"}


def _expected_string(value: Any, value_type: str, places: int) -> str:
    if value_type == "string":
        return str(value)
    return canonical_decimal(Decimal(str(value)), places if value_type == "decimal" else 0)


def _question_table(source: Dict[str, Any]) -> str:
    """The table a question is about; a relationship belongs to its child."""
    if "table" in source:
        return str(source["table"])
    return str(source.get("relationship", "")).split(".", 1)[0]


def _invariant_id(source: Dict[str, Any]) -> str:
    parts = [str(v).replace(" -> ", "->") for k, v in source.items() if k != "kind"]
    return ".".join(parts + [str(source.get("kind", "invariant"))])


def _rate_invariants(schema: "SchemaConfig") -> List[Invariant]:
    """A declared rate holds to the nearest row: the matching count is within
    one of rate times the window's row count, which is as exact as an integer
    count of rows can be."""
    from misata.evalpack import rate_anchors

    out = []
    for anchor in rate_anchors(schema):
        rc = anchor.rate_curve
        time_col = quote_ident(rc.time_column)
        start = quote_literal(str(anchor.start))
        end = quote_literal(str(anchor.end))
        sql = (
            f"SELECT ABS(SUM(CASE WHEN {quote_ident(rc.column)} = {quote_literal(rc.true_value)} "
            f"THEN 1 ELSE 0 END) - {anchor.rate!r} * COUNT(*)) < 1 "
            f"FROM {quote_ident(rc.table)} "
            f"WHERE {time_col} >= CAST({start} AS TIMESTAMP) "
            f"AND {time_col} < CAST({end} AS TIMESTAMP)"
        )
        out.append(Invariant(
            id=f"{rc.table}.{rc.column}.{anchor.period}.rate_curve_anchor",
            kind="rate_curve_anchor", sql=sql, expected="true", value_type="boolean",
            table=rc.table,
        ))
    return out


def _unique_invariants(schema: "SchemaConfig") -> List[Invariant]:
    out = []
    for table in schema.tables:
        for column in schema.get_columns(table.name):
            if not column.unique:
                continue
            col = quote_ident(column.name)
            out.append(Invariant(
                id=f"{table.name}.{column.name}.unique",
                kind="unique",
                sql=f"SELECT COUNT({col}) - COUNT(DISTINCT {col}) FROM {quote_ident(table.name)}",
                expected="0", value_type="integer", table=table.name,
            ))
    return out


_ROW_RULE_OPERATORS = {">", ">=", "<", "<="}


def _written_columns(schema: SchemaConfig, table: str) -> set[str]:
    """The columns of ``table``: those it declares and those a degradation writes on it."""
    declared = {c.name for c in schema.get_columns(table)}
    return declared.union(*(spec.written_columns() for spec in schema.degradations
                            if spec.table == table))


def disturbed_columns(schema: "SchemaConfig") -> Optional[set]:
    """Columns a dirt declaration is meant to break; None when noise touches every column.

    Typos, outliers, missingness and late arrivals plant values outside a
    column's rules on purpose, so row-level rules are not attested there.
    Returned as ``(table, column)`` pairs.
    """
    noise = schema.noise_config
    if noise is not None and noise.mode != "off" and (
            noise.null_rate or noise.outlier_rate or noise.typo_rate):
        return None
    return _declared_dirt(schema)


def _declared_dirt(schema: SchemaConfig) -> set[tuple[str, str]]:
    """``(table, column)`` pairs a typo, outlier, missingness or late-arrival declaration breaks."""
    disturbed: set[tuple[str, str]] = set()
    declarations: List[BaseModel] = [*schema.typos, *schema.outliers, *schema.missingness,
                                     *schema.late_arrivals]
    for declaration in declarations:
        table = getattr(declaration, "table", None)
        if not table:
            continue
        names = _written_columns(schema, table)
        for value in declaration.model_dump().values():
            for name in value if isinstance(value, list) else [value]:
                if isinstance(name, str) and name in names:
                    disturbed.add((table, name))
    return disturbed


def _row_rule_invariants(schema: "SchemaConfig") -> List[Invariant]:
    """Row-level rules the engine enforces by construction, each counted as violations.

    Declared inequalities and ranges between columns, a declared string
    domain (a DDL ``CHECK (... IN (...))`` or ``choices``, with the values a
    ``propagate_to`` cascade writes into the column) and a declared NOT NULL. A column's ``nullable`` counts only when it was set: the
    model's default of False is not a declaration.
    """
    disturbed = disturbed_columns(schema)
    if disturbed is None:
        return []
    # A lifecycle's states are its state column's domain, attested with its
    # history; a stock flow writes its own SKUs and periods, attested with its
    # ledger.
    identity_owned = {(lc.table, lc.state_column) for lc in schema.lifecycles}
    identity_owned |= {(sf.table, c) for sf in schema.stock_flows
                        for c in (sf.sku_column, sf.period_column)}
    # A cascade's value belongs to the column it writes; where it may appear
    # is attested by the cascade's own invariants.
    cascaded = _cascaded_values(schema)
    out = []

    def violations(table: str, name: str, where: str) -> Invariant:
        return Invariant(id=f"{table}.{name}", kind=name.rsplit(".", 1)[-1],
                         sql=f"SELECT COUNT(*) FROM {quote_ident(table)} WHERE {where}",
                         expected="0", value_type="integer", table=table)

    for table in schema.tables:
        columns = {c.name: c for c in schema.get_columns(table.name)}
        for rule in table.constraints:
            touched = {rule.column_a, rule.column_b, rule.column, rule.low_column,
                       rule.high_column} - {None}
            if not touched <= set(columns) or any((table.name, c) in disturbed for c in touched):
                continue
            if rule.type == "inequality" and rule.operator in _ROW_RULE_OPERATORS:
                a, b = quote_ident(str(rule.column_a)), quote_ident(str(rule.column_b))
                out.append(violations(
                    table.name, f"{rule.column_a}{rule.operator}{rule.column_b}.inequality",
                    f"{a} IS NOT NULL AND {b} IS NOT NULL AND NOT ({a} {rule.operator} {b})"))
            elif rule.type == "col_range":
                low, col = quote_ident(str(rule.low_column)), quote_ident(str(rule.column))
                high = quote_ident(str(rule.high_column))
                out.append(violations(
                    table.name, f"{rule.column}.col_range",
                    f"{col} IS NOT NULL AND NOT ({low} <= {col} AND {col} <= {high})"))
        for column in columns.values():
            if (table.name, column.name) in disturbed:
                continue
            col = quote_ident(column.name)
            if not column.nullable and "nullable" in column.model_fields_set:
                out.append(violations(table.name, f"{column.name}.not_null", f"{col} IS NULL"))
            choices = (column.distribution_params or {}).get("choices")
            if column.type == "categorical" and choices and all(
                    isinstance(c, str) for c in choices) and (
                    (table.name, column.name) not in identity_owned):
                written = cascaded.get((table.name, column.name), [])
                domain = ", ".join(quote_literal(c) for c in dict.fromkeys(
                    [*choices, *(str(v) for v in written)]))
                out.append(violations(
                    table.name, f"{column.name}.domain",
                    f"{col} IS NOT NULL AND CAST({col} AS VARCHAR) NOT IN ({domain})"))
    return out


def _cascaded_values(schema: SchemaConfig) -> dict[tuple[str, str], list[Any]]:
    """The values each ``(table, column)`` receives from ``propagate_to`` cascades."""
    written: dict[tuple[str, str], list[Any]] = {}
    for event in schema.events or []:
        for child, overrides in (event.propagate_to or {}).items():
            for column, value in overrides.items():
                written.setdefault((child, column), []).append(value)
    return written


_SQL_COMPARATORS = {ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">="}


def _event_condition_sql(schema: SchemaConfig, table: str, condition: str,
                         alias: str) -> str | None:
    """A cascade's pandas condition as a SQL predicate on ``alias``, or None.

    Comparisons of a column with a literal, bare boolean columns, and their
    combinations with ``and``, ``or``, ``not``, ``&``, ``|`` and ``~`` are
    translated (a bare column only when it is boolean); anything else returns None. Each comparison is read as the
    column's declared type and a missing value compares as pandas does:
    unequal to everything and never ordered.
    """
    try:
        tree = ast.parse(condition.strip(), mode="eval").body
    except SyntaxError:
        return None
    columns = {c.name: c for c in schema.get_columns(table)}
    return _condition_node_sql(tree, columns, alias)


def _condition_node_sql(node: ast.AST, columns: dict[str, Any], alias: str) -> str | None:
    if isinstance(node, (ast.BoolOp, ast.BinOp)):
        joiner = {ast.And: " AND ", ast.BitAnd: " AND ", ast.Or: " OR ", ast.BitOr: " OR "}.get(
            type(node.op))
        parts = [_condition_node_sql(n, columns, alias)
                 for n in (node.values if isinstance(node, ast.BoolOp) else [node.left, node.right])]
        if joiner is None or any(p is None for p in parts):
            return None
        return "(" + joiner.join(str(p) for p in parts) + ")"
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.Not, ast.Invert)):
        inner = _condition_node_sql(node.operand, columns, alias)
        return None if inner is None else f"(NOT {inner})"
    if isinstance(node, ast.Name) and node.id in columns and columns[node.id].type == "boolean":
        return f"COALESCE({_typed_condition(columns[node.id], node.id, True, alias)}, FALSE)"
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        return _comparison_sql(node.left, node.ops[0], node.comparators[0], columns, alias)
    return None


def _comparison_sql(left: ast.AST, op: ast.cmpop, right: ast.AST, columns: dict[str, Any],
                    alias: str) -> str | None:
    if isinstance(right, ast.Name) and isinstance(left, ast.Constant):
        flipped = {ast.Lt: ast.Gt(), ast.LtE: ast.GtE(), ast.Gt: ast.Lt(), ast.GtE: ast.LtE()}
        left, right, op = right, left, flipped.get(type(op), op)
    if not (isinstance(left, ast.Name) and left.id in columns and isinstance(right, ast.Constant)):
        return None
    declared, column, value = columns[left.id], left.id, right.value
    equal = f"COALESCE({_typed_condition(declared, column, value, alias)}, FALSE)"
    if isinstance(op, ast.Eq):
        return equal
    if isinstance(op, ast.NotEq):
        return f"(NOT {equal})"
    if type(op) not in _SQL_COMPARATORS:
        return None
    from misata.conditions import coerce_condition, condition_values

    try:
        values = coerce_condition(declared, value)
    except ValueError:
        values = condition_values(value)
    sql_type = _condition_sql_type(declared, values)
    return (f"COALESCE(TRY_CAST({alias}.{quote_ident(column)} AS {sql_type}) "
            f"{_SQL_COMPARATORS[type(op)]} {_condition_literal(values[0], sql_type)}, FALSE)")


def _cascade_claims(schema: SchemaConfig) -> tuple[list[Invariant], list[dict[str, str]]]:
    """What each ``propagate_to`` cascade guarantees, and the cascades it cannot certify.

    The children of every parent the event's condition selects carry the
    cascaded value (``cascade``). When the value is outside the column's
    declared choices or range and no other cascade writes the column, no
    other child carries it either (``cascade_only``); a value the column
    may draw itself certifies no ``cascade_only``. A cascade whose condition
    is not a plain comparison, whose columns noise disturbs, or which has no
    relationship to follow is listed as skipped with the reason.
    """
    held: list[Invariant] = []
    skipped: list[dict[str, str]] = []
    disturbed = disturbed_columns(schema)
    writers: dict[tuple[str, str], int] = {}
    for event in schema.events or []:
        for child, overrides in (event.propagate_to or {}).items():
            for column in overrides:
                writers[(child, column)] = writers.get((child, column), 0) + 1
    for event in schema.events or []:
        for child, overrides in (event.propagate_to or {}).items():
            for column, value in overrides.items():
                claim = _CascadeClaim(schema, event, child, column, value)
                reason = claim.unreadable(disturbed)
                if reason:
                    skipped.append({"id": claim.claim_id("cascade"), "reason": reason})
                    continue
                held.append(claim.applied())
                if writers[(child, column)] == 1 and claim.value_marks_the_cascade():
                    held.append(claim.exclusive())
    return held, skipped


@dataclass
class _CascadeClaim:
    """One ``propagate_to`` override: ``event`` sets ``child.column`` to ``value``."""

    schema: SchemaConfig
    event: Any
    child: str
    column: str
    value: Any

    def claim_id(self, kind: str) -> str:
        return f"{self.child}.{self.column}.{kind}.{self.event.name}"

    @property
    def relationship(self) -> Any:
        return next((r for r in self.schema.relationships
                     if r.parent_table == self.event.table and r.child_table == self.child), None)

    @property
    def condition(self) -> str | None:
        return _event_condition_sql(self.schema, self.event.table, self.event.condition, "p")

    def unreadable(self, disturbed: Optional[set]) -> str | None:
        """Why the rows cannot show whether the cascade held, or None."""
        if self.relationship is None:
            return f"no relationship from {self.event.table} to {self.child} to follow"
        if self.condition is None:
            return f"the condition {self.event.condition!r} has no SQL reading"
        if self.column not in {c.name for c in self.schema.get_columns(self.child)}:
            return f"{self.child} declares no column {self.column}"
        read = {(self.child, self.column)} | {
            (self.event.table, n.id) for n in ast.walk(ast.parse(self.event.condition.strip(),
                                                                 mode="eval"))
            if isinstance(n, ast.Name)}
        if disturbed is None or read & disturbed:
            return "noise disturbs a column the cascade reads or writes"
        return None

    def value_marks_the_cascade(self) -> bool:
        """True when no row draws the cascaded value, so only the cascade writes it.

        The value lies outside the column's declared ``choices``, or below
        its ``min`` or above its ``max``. A column declaring neither can draw
        the value itself, so a row carrying it says nothing about the cascade.
        """
        declared = next(c for c in self.schema.get_columns(self.child) if c.name == self.column)
        params = declared.distribution_params or {}
        choices = params.get("choices")
        if choices:
            return not any(str(c) == str(self.value) for c in choices)
        try:
            value = float(self.value)
        except (TypeError, ValueError):
            return False
        low, high = params.get("min"), params.get("max")
        numeric = (int, float)
        return ((isinstance(low, numeric) and value < low)
                or (isinstance(high, numeric) and value > high))

    def _joined(self) -> tuple[str, str]:
        rel = self.relationship
        declared = next(c for c in self.schema.get_columns(self.child) if c.name == self.column)
        carries = f"COALESCE({_typed_condition(declared, self.column, self.value, 'c')}, FALSE)"
        join = (f"FROM {quote_ident(self.child)} c LEFT JOIN {quote_ident(self.event.table)} p "
                f"ON c.{quote_ident(rel.child_key)} = p.{quote_ident(rel.parent_key)}")
        return join, carries

    def applied(self) -> Invariant:
        join, carries = self._joined()
        return Invariant(id=self.claim_id("cascade"), kind="cascade",
                         sql=f"SELECT COUNT(*) {join} WHERE p.{quote_ident(self.relationship.parent_key)} "
                             f"IS NOT NULL AND {self.condition} AND NOT {carries}",
                         expected="0", value_type="integer", table=self.child)

    def exclusive(self) -> Invariant:
        join, carries = self._joined()
        return Invariant(id=self.claim_id("cascade_only"), kind="cascade",
                         sql=f"SELECT COUNT(*) {join} WHERE {carries} "
                             f"AND NOT COALESCE({self.condition}, FALSE)",
                         expected="0", value_type="integer", table=self.child)


def _condition_sql_type(declared: Any, values: list[Any]) -> str:
    """The type a condition compares as: the column's declared type, else its values'."""
    if declared is not None and declared.type in _DECLARED_TYPES:
        return _DECLARED_TYPES[declared.type]
    if all(isinstance(v, bool) for v in values):
        return "BOOLEAN"
    if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
        return "DOUBLE"
    return "VARCHAR"


def _condition_literal(value: Any, sql_type: str) -> str:
    """``value`` as a SQL literal of ``sql_type``; a timestamp is written in ISO form."""
    if hasattr(value, "isoformat") and not isinstance(value, str):
        text = value.date().isoformat() if sql_type == "DATE" else value.isoformat(sep=" ")
        return f"TRY_CAST({quote_literal(text)} AS {sql_type})"
    return f"TRY_CAST({quote_literal(value)} AS {sql_type})"


def _parent_condition(schema: SchemaConfig, table: str, column: str, value: Any,
                      alias: str = "p") -> str:
    """``alias.column`` holds ``value``, or one of them for a list, compared as typed values.

    The values are read as the column's declared type, exactly as generation
    reads them (:func:`misata.conditions.coerce_condition`), and both sides
    of the comparison go through the same SQL type, so a value stored as
    text in a CSV compares equal to the number, date or boolean it spells.
    """
    declared = next((c for c in schema.get_columns(table) if c.name == column), None)
    return _typed_condition(declared, column, value, alias)


def _typed_condition(declared: Any, column: str, value: Any, alias: str) -> str:
    """``alias.column`` holds ``value`` (one of them, for a list), both sides read as one type.

    ``declared`` is the column's :class:`~misata.schema.Column`, or None to
    read the values as written.
    """
    from misata.conditions import coerce_condition, condition_values

    try:
        values = coerce_condition(declared, value)
    except ValueError:
        values = condition_values(value)
    sql_type = _condition_sql_type(declared, values)
    literals = ", ".join(_condition_literal(v, sql_type) for v in values)
    return f"TRY_CAST({alias}.{quote_ident(column)} AS {sql_type}) IN ({literals})"


def _noise_reaches(schema: SchemaConfig, table: str, columns: list[str]) -> list[str]:
    """How ``noise_config`` reaches ``columns`` of ``table``, one sentence per kind of noise.

    A kind with a column list reaches only the columns it names; one without
    reaches every column ``protected_columns`` does not exclude.
    """
    noise = schema.noise_config
    if noise is None or noise.mode == "off":
        return []
    out = []
    for kind in ("null", "outlier", "typo"):
        named = getattr(noise, f"{kind}_columns")
        hit = [c for c in columns if getattr(noise, f"{kind}_rate")
               and c not in noise.protected_columns and (named is None or c in named)]
        if hit:
            scope = (f"{kind}_columns {named}" if named is not None
                     else "every column outside protected_columns")
            out.append(f"noise_config {kind}_rate applies to {scope}, including "
                       f"{', '.join(f'{table}.{c}' for c in hit)}")
    return out


def _disturbed_conditions(schema: SchemaConfig, rel: Relationship) -> str | None:
    """Why the parents ``rel`` owes children can no longer be read off its columns, or None."""
    columns = [*(rel.filters or {}), *(rel.min_children_when or {})]
    reasons = _noise_reaches(schema, rel.parent_table, columns)
    dirt = _declared_dirt(schema)
    hit = [c for c in columns if (rel.parent_table, c) in dirt]
    if hit:
        reasons.append(f"{', '.join(f'{rel.parent_table}.{c}' for c in hit)} is disturbed "
                       f"by a dirt declaration")
    if not reasons:
        return None
    return ("; ".join(reasons) + ", after the children were drawn, so the condition no "
            "longer says which parents were owed children")


def _min_children_invariant(rel: Relationship, owed: str) -> Invariant:
    parent, child = quote_ident(rel.parent_table), quote_ident(rel.child_table)
    pk, fk = quote_ident(rel.parent_key), quote_ident(rel.child_key)
    return Invariant(
        id=f"{rel.parent_table}.{rel.parent_key}->{rel.child_table}.{rel.child_key}"
           f".min_children",
        kind="min_children",
        sql=(f"SELECT COUNT(*) FROM {parent} p LEFT JOIN (SELECT {fk} AS k, COUNT(*) AS n "
             f"FROM {child} GROUP BY {fk}) c ON c.k = p.{pk} "
             f"WHERE COALESCE(c.n, 0) < {int(rel.min_children)}{owed}"),
        expected="0", value_type="integer", table=rel.child_table,
    )


def _in_force_clause(schema: SchemaConfig, rel: Relationship) -> str:
    """The SQL condition on parent ``p`` that it owes children: its span meets the owed window.

    Empty unless :func:`misata.intervals.owed_window` restricts the parents.
    """
    from misata.intervals import end_is_whole_day, owed_window

    window = owed_window(schema, rel)
    if window is None:
        return ""
    first, last = (quote_literal(t.floor("us").isoformat(sep=" ")) for t in window)
    born = f"CAST(p.{quote_ident(str(rel.parent_time))} AS TIMESTAMP)"
    end = f"CAST(p.{quote_ident(str(rel.parent_end))} AS TIMESTAMP)"
    reaches = (f"{end} + INTERVAL 1 DAY > CAST({first} AS TIMESTAMP)" if end_is_whole_day(schema, rel)
               else f"{end} >= CAST({first} AS TIMESTAMP)")
    return (f" AND ({born} IS NULL OR {born} <= CAST({last} AS TIMESTAMP))"
            f" AND ({end} IS NULL OR {reaches})")


def _min_children_claims(schema: SchemaConfig) -> tuple[list[Invariant], list[dict[str, str]]]:
    """Every parent a relationship owes children has at least its declared minimum.

    A relationship with ``min_children_when`` owes children only to the
    parents matching it and its ``filters``; the rest are not counted. One
    whose condition columns a dirt declaration disturbs is skipped and named
    with the reason. ``filters`` without ``min_children_when`` leave every
    unmatched parent childless by design, so that relationship is not
    certified. Under containment only the parents in force over the child
    time's declared window are counted.
    """
    held: list[Invariant] = []
    skipped: list[dict[str, str]] = []
    for rel in schema.relationships:
        if rel.min_children < 1 or (rel.filters and not rel.min_children_when):
            continue
        in_force = _in_force_clause(schema, rel)
        if not rel.min_children_when:
            held.append(_min_children_invariant(rel, in_force))
            continue
        conditions = [*(rel.filters or {}).items(), *rel.min_children_when.items()]
        owed = " AND " + " AND ".join(_parent_condition(schema, rel.parent_table, column, value)
                                      for column, value in conditions) + in_force
        invariant = _min_children_invariant(rel, owed)
        reason = _disturbed_conditions(schema, rel)
        if reason:
            skipped.append({"id": invariant.id, "kind": invariant.kind,
                            "table": invariant.table, "reason": reason})
        else:
            held.append(invariant)
    return held, skipped


def _max_children_claims(schema: SchemaConfig) -> list[Invariant]:
    """No parent key holds more children than its relationship's ``max_children``.

    Child keys are counted as written, so a key no parent holds is counted
    too; the foreign-key invariant answers whether it exists.
    """
    held: list[Invariant] = []
    for rel in schema.relationships:
        if rel.max_children is None:
            continue
        child, fk = quote_ident(rel.child_table), quote_ident(rel.child_key)
        held.append(Invariant(
            id=f"{rel.parent_table}.{rel.parent_key}->{rel.child_table}.{rel.child_key}"
               f".max_children",
            kind="max_children",
            sql=(f"SELECT COUNT(*) FROM (SELECT {fk} FROM {child} WHERE {fk} IS NOT NULL "
                 f"GROUP BY {fk} HAVING COUNT(*) > {int(rel.max_children)}) over_bound"),
            expected="0", value_type="integer", table=rel.child_table,
        ))
    return held


def _first_child_disturbed(schema: SchemaConfig, rel: Relationship) -> str | None:
    """Why ``rel``'s first children can no longer be read off the rows, or None.

    A dirt declaration or a later pass that rewrites the child's time or a
    set column leaves them unrecognisable. The relationship's own
    containment is not one: the first child sits at the parent's time, which
    begins the parent's span, so containment leaves it in place. That holds
    because feasibility refuses a date child under a datetime parent, whose
    midnight would fall before the span begins.
    """
    from misata.composition import writers_after

    link = f"{rel.parent_table}->{rel.child_table}"
    columns = [str(rel.child_time), *(rel.first_child or {})]
    disturbed = disturbed_columns(schema)
    reasons = _noise_reaches(schema, rel.child_table, columns)
    for column in columns:
        if disturbed is not None and (rel.child_table, column) in disturbed:
            reasons.append(f"{rel.child_table}.{column} is disturbed by a dirt declaration")
        late = [w for w in writers_after(schema, rel.child_table, column, "columns")
                if not w.endswith(f" {link}")]
        if late:
            reasons.append(f"{rel.child_table}.{column} is rewritten by {', '.join(late)}")
    return "; ".join(reasons) + ", after the first children were placed" if reasons else None


def _first_child_claims(schema: SchemaConfig) -> tuple[list[Invariant], list[dict[str, str]]]:
    """Every parent with children has a child at its own time holding each ``first_child`` value.

    A date child is compared on the parent's day, any other on the instant.
    Each value is compared as its column's declared type. Temporal
    eligibility's own invariant says no child precedes the parent's time.
    """
    held: list[Invariant] = []
    skipped: list[dict[str, str]] = []
    for rel in schema.relationships:
        if not rel.first_child or not (rel.parent_time and rel.child_time):
            continue
        parent, child = quote_ident(rel.parent_table), quote_ident(rel.child_table)
        pk, fk = quote_ident(rel.parent_key), quote_ident(rel.child_key)
        declared = next((c for c in schema.get_columns(rel.child_table)
                         if c.name == rel.child_time), None)
        cast = "DATE" if declared is not None and declared.type == "date" else "TIMESTAMP"
        born = f"CAST(p.{quote_ident(rel.parent_time)} AS {cast})"
        held_values = " AND ".join(
            [f"CAST(c.{quote_ident(rel.child_time)} AS {cast}) = {born}",
             *(_parent_condition(schema, rel.child_table, column, value, alias="c")
               for column, value in rel.first_child.items())])
        invariant = Invariant(
            id=f"{rel.parent_table}.{rel.parent_key}->{rel.child_table}.{rel.child_key}"
               f".first_child",
            kind="first_child",
            sql=(f"SELECT COUNT(*) FROM {parent} p WHERE {born} IS NOT NULL "
                 f"AND EXISTS (SELECT 1 FROM {child} c WHERE c.{fk} = p.{pk}) "
                 f"AND NOT EXISTS (SELECT 1 FROM {child} c WHERE c.{fk} = p.{pk} "
                 f"AND {held_values})"),
            expected="0", value_type="integer", table=rel.child_table)
        reason = _first_child_disturbed(schema, rel)
        if reason:
            skipped.append({"id": invariant.id, "kind": invariant.kind,
                            "table": invariant.table, "reason": reason})
        else:
            held.append(invariant)
    return held, skipped


def _partition_invariants(schema: "SchemaConfig") -> List[Invariant]:
    """A child shares every ``partition_by`` column with the parent it points at."""
    out = []
    for rel in schema.relationships:
        if not rel.partition_by:
            continue
        parent, child = quote_ident(rel.parent_table), quote_ident(rel.child_table)
        pk, fk = quote_ident(rel.parent_key), quote_ident(rel.child_key)
        differs = " OR ".join(f"p.{quote_ident(c)} IS DISTINCT FROM c.{quote_ident(c)}"
                              for c in rel.partition_by)
        out.append(Invariant(
            id=f"{rel.parent_table}.{rel.parent_key}->{rel.child_table}.{rel.child_key}"
               f".partition_by",
            kind="partition_by",
            sql=f"SELECT COUNT(*) FROM {child} c JOIN {parent} p ON p.{pk} = c.{fk} "
                f"WHERE {differs}",
            expected="0", value_type="integer", table=rel.child_table,
        ))
    return out


def acyclic_sql(table: str, from_column: str, to_column: str, where: str = "") -> str:
    """Count the nodes on or downstream of a cycle among an edge table's rows.

    Kahn's algorithm as a keyed recursive CTE: every node starts with its
    in-degree, and each round removes the nodes left with none, lowering
    their successors' counts. The rounds stop after the longest path whether
    or not a cycle exists, and a node still holding a count afterwards sits
    on a cycle or below one. Zero means the graph is acyclic. Needs DuckDB
    1.3 or later for ``USING KEY``.
    """
    src, dst = quote_ident(from_column), quote_ident(to_column)
    filtered = f" WHERE {where}" if where else ""
    return (
        "WITH RECURSIVE e AS ("
        f"SELECT DISTINCT {src} AS src, {dst} AS dst FROM {quote_ident(table)}{filtered}), "
        "nodes AS (SELECT src AS n FROM e UNION SELECT dst FROM e), "
        "peel(n, remaining) USING KEY (n) AS ("
        "SELECT nodes.n, COALESCE(indegree.c, 0) FROM nodes LEFT JOIN "
        "(SELECT dst, COUNT(*) AS c FROM e GROUP BY dst) indegree ON indegree.dst = nodes.n "
        "UNION "
        "SELECT e.dst, ANY_VALUE(r.remaining) - COUNT(*) "
        "FROM peel w JOIN e ON e.src = w.n JOIN recurring.peel r ON r.n = e.dst "
        "WHERE w.remaining = 0 GROUP BY e.dst) "
        "SELECT COUNT(*) FROM peel WHERE remaining > 0"
    )


def _graph_invariants(schema: "SchemaConfig") -> List[Invariant]:
    """Declared graph structure: an acyclic background and exact motif counts.

    A ``dag_edges`` table has no cycle, except inside the cases a
    ``graph_motifs`` declaration on the same endpoints planted. Each motif
    kind carries exactly its planned number of edges, and a flag column marks
    exactly the flagged ones.
    """
    from misata.graphs import planned_motif_edges

    rows = {t.name: t.row_count for t in schema.tables}
    out = []
    for dag in schema.dag_edges:
        cases = [m.case_column for m in schema.graph_motifs
                 if (m.table, m.from_column, m.to_column) == (dag.table, dag.from_column,
                                                              dag.to_column)]
        where = " AND ".join(f"COALESCE(CAST({quote_ident(c)} AS VARCHAR), '') = ''"
                             for c in cases)
        out.append(Invariant(
            id=f"{dag.table}.{dag.from_column}->{dag.to_column}.acyclic",
            kind="acyclic", sql=acyclic_sql(dag.table, dag.from_column, dag.to_column, where),
            expected="0", value_type="integer", table=dag.table,
        ))
    for motif in schema.graph_motifs:
        if motif.table not in rows:
            continue
        table = quote_ident(motif.table)
        label = quote_ident(motif.label_column)
        planned = planned_motif_edges(motif, rows[motif.table])
        for kind in sorted({k for k, _ in planned}):
            edges = sum(n for (k, _), n in planned.items() if k == kind)
            out.append(Invariant(
                id=f"{motif.table}.{motif.name}.{kind}.motif_edges", kind="motif_edges",
                sql=f"SELECT COUNT(*) FROM {table} WHERE {label} = {quote_literal(kind)}",
                expected=str(edges), value_type="integer", table=motif.table,
            ))
        if motif.flag_column:
            flag = quote_ident(motif.flag_column)
            flagged = sum(n for (_, f), n in planned.items() if f)
            out.append(Invariant(
                id=f"{motif.table}.{motif.name}.flagged_edges", kind="flagged_edges",
                sql=f"SELECT COUNT(*) FROM {table} WHERE CAST({flag} AS BOOLEAN)",
                expected=str(flagged), value_type="integer", table=motif.table,
            ))
    return out


def _lifecycle_invariants(schema: "SchemaConfig") -> List[Invariant]:
    """Declared lifecycles: every row's history is a route to its state, and the mix is the weights.

    For a row in state S, every timestamped state on one route from
    ``initial`` to S is set, in route order and not before ``start_column``,
    and every other timestamp is NULL. Each state's row count is within one row of its
    share of the table, which is what largest-remainder allocation
    guarantees whatever the table's final size. When routes stop at the
    lifecycle's end, the mix is what the end left unfinished rather than
    the weights, so the certificate checks instead that no state was
    entered after the end.
    """
    disturbed = disturbed_columns(schema)
    if disturbed is None:
        return []
    out = []
    for spec in schema.lifecycles:
        columns = {c.name for c in schema.get_columns(spec.table)}
        stamps = [c for c in spec.timestamp_columns() if c in columns]
        start = spec.start_column if spec.start_column in columns else None
        if spec.state_column not in columns or any(
                (spec.table, c) in disturbed for c in [spec.state_column, start, *stamps] if c):
            continue
        paths = {s: r for s in spec.state_names() if (r := spec.routes_to(s))}
        if not paths:
            continue
        table, state = quote_ident(spec.table), quote_ident(spec.state_column)

        def at(column: str) -> str:
            return f"CAST({quote_ident(column)} AS TIMESTAMP)"

        legal = []
        for name, routes in paths.items():
            for path, _ in routes:
                on = [c for c in (spec.timestamp_of(s) for s in path) if c in stamps]
                terms = [f"{quote_ident(c)} IS NOT NULL" for c in on]
                terms += [f"{quote_ident(c)} IS NULL" for c in stamps if c not in on]
                terms += [f"{at(a)} <= {at(b)}" for a, b in pairwise(on)]
                if start and on:
                    terms.append(f"({quote_ident(start)} IS NULL OR {at(start)} <= {at(on[0])})")
                clause = f"({state} = {quote_literal(name)} AND {' AND '.join(terms or ['TRUE'])})"
                if clause not in legal:
                    legal.append(clause)
        out.append(Invariant(
            id=f"{spec.table}.{spec.name}.lifecycle_history", kind="lifecycle_history",
            sql=f"SELECT COUNT(*) FROM {table} WHERE NOT COALESCE({' OR '.join(legal)}, FALSE)",
            expected="0", value_type="integer", table=spec.table,
        ))

        if spec.overrun == "stop" and spec.end is not None and stamps:
            after = " OR ".join(f"{at(c)} > CAST({quote_literal(spec.end)} AS TIMESTAMP)"
                                for c in stamps)
            out.append(Invariant(
                id=f"{spec.table}.{spec.name}.lifecycle_end", kind="lifecycle_end",
                sql=f"SELECT COUNT(*) FROM {table} WHERE {after}",
                expected="0", value_type="integer", table=spec.table,
            ))
            continue
        weights = {s: float((spec.weights or {}).get(s, 0.0)) for s in paths}
        if not spec.weights:
            weights = dict.fromkeys(paths, 1.0)
        total = sum(weights.values())
        if total <= 0:
            continue
        shares = ", ".join(f"({quote_literal(s)}, {w / total!r})" for s, w in weights.items())
        out.append(Invariant(
            id=f"{spec.table}.{spec.name}.lifecycle_mix", kind="lifecycle_mix",
            sql=(f"SELECT COUNT(*) FROM (SELECT d.share, COUNT(t.{state}) AS n "
                 f"FROM (VALUES {shares}) d(state, share) LEFT JOIN {table} t "
                 f"ON t.{state} = d.state GROUP BY d.state, d.share) "
                 f"WHERE ABS(n - share * (SELECT COUNT(*) FROM {table})) >= 1"),
            expected="0", value_type="integer", table=spec.table,
        ))
    return out


def _relationship_to(schema: "SchemaConfig", child: str, parent: str) -> Optional[Any]:
    return next((r for r in schema.relationships
                 if r.child_table == child and r.parent_table == parent), None)


def _cross_table_bound_invariants(schema: "SchemaConfig") -> List[Invariant]:
    """Declared ``lte_parent`` and ``sum_lte_parent`` bounds, under the JOIN.

    Compared with half a unit of the column's declared precision as slack, so
    a sum of cents that equals its cap is not failed by binary rounding.
    """
    from misata.crosstable import collect_cross_table_constraints
    from misata.shares import measure_decimals

    disturbed = disturbed_columns(schema)
    if disturbed is None:
        return []
    out = []
    for child_name, rule in collect_cross_table_constraints(schema):
        rel = _relationship_to(schema, child_name, str(rule.parent_table))
        if rel is None or (child_name, rule.column) in disturbed:
            continue
        child, parent = quote_ident(child_name), quote_ident(str(rule.parent_table))
        col, pcol = quote_ident(str(rule.column)), quote_ident(str(rule.parent_column))
        pk, fk = quote_ident(rel.parent_key), quote_ident(rel.child_key)
        slack = 0.5 * 10 ** -measure_decimals(schema, child_name, str(rule.column))
        if rule.type == "lte_parent":
            sql = (f"SELECT COUNT(*) FROM {child} c JOIN {parent} p ON p.{pk} = c.{fk} "
                   f"WHERE c.{col} > p.{pcol} + {slack!r}")
        else:
            sql = (f"SELECT COUNT(*) FROM (SELECT {fk} AS k, SUM({col}) AS s FROM {child} "
                   f"WHERE {fk} IS NOT NULL GROUP BY {fk}) x JOIN {parent} p ON p.{pk} = x.k "
                   f"WHERE x.s > p.{pcol} + {slack!r}")
        out.append(Invariant(id=f"{child_name}.{rule.name}.{rule.type}", kind=rule.type,
                             sql=sql, expected="0", value_type="integer", table=child_name))
    return out


def _stock_flow_invariants(schema: "SchemaConfig") -> List[Invariant]:
    """Stock ledgers: each row balances, each period opens where the last
    closed, no level is negative unless declared, and a declared opening is
    where each SKU starts. A ledger posted from sources also matches its
    postings, its entities' openings and balances, and its fees."""
    out = []
    for spec in schema.stock_flows:
        out += _ledger_invariants(spec)
        if spec.sourced:
            out += _posted_ledger_invariants(schema, spec)
    return out


def _ledger_invariants(spec: StockFlowIdentity) -> list[Invariant]:
    """Row arithmetic, the chain across periods, non-negativity and a declared opening."""
    t = quote_ident(spec.table)
    sku, period = quote_ident(spec.sku_column), quote_ident(spec.period_column)
    o, r = quote_ident(spec.open_column), quote_ident(spec.received_column)
    s, c = quote_ident(spec.shipped_column), quote_ident(spec.close_column)
    base = f"{spec.table}.stock_flow"
    out = [Invariant(
        id=f"{base}.arithmetic", kind="stock_flow_arithmetic",
        sql=f"SELECT COUNT(*) FROM {t} WHERE ABS({o} + {r} - {s} - {c}) > 0.001",
        expected="0", value_type="integer", table=spec.table)]
    if not spec.allow_negative:
        out.append(Invariant(
            id=f"{base}.non_negative", kind="stock_flow_negative",
            sql=f"SELECT COUNT(*) FROM {t} WHERE {o} < 0 OR {r} < 0 OR {s} < 0 OR {c} < 0",
            expected="0", value_type="integer", table=spec.table))
    if spec.periods:
        ordinal = " ".join(f"WHEN {quote_literal(str(p))} THEN {i}"
                           for i, p in enumerate(spec.periods))
        order = f"CASE CAST({period} AS VARCHAR) {ordinal} END"
        within = (f" WHERE CAST({period} AS VARCHAR) IN "
                  f"({', '.join(quote_literal(str(p)) for p in spec.periods)})")
    else:
        order, within = f"CAST({period} AS VARCHAR)", ""
    out.append(Invariant(
        id=f"{base}.chain", kind="stock_flow_chain",
        sql=(f"SELECT COUNT(*) FROM (SELECT {o} AS o, LAG({c}) OVER (PARTITION BY {sku} "
             f"ORDER BY {order}) AS prev FROM {t}{within}) "
             f"WHERE prev IS NOT NULL AND ABS(o - prev) > 0.001"),
        expected="0", value_type="integer", table=spec.table))
    if spec.opening:
        declared = ", ".join(f"({quote_literal(k)}, {int(v)})" for k, v in spec.opening.items())
        out.append(Invariant(
            id=f"{base}.opening", kind="stock_flow_opening",
            sql=(f"SELECT COUNT(*) FROM (VALUES {declared}) d(sku, qty) LEFT JOIN {t} x "
                 f"ON CAST(x.{sku} AS VARCHAR) = d.sku AND CAST(x.{period} AS VARCHAR) = "
                 f"{quote_literal(str(spec.periods[0]))} "
                 f"WHERE x.{o} IS NULL OR ABS(x.{o} - d.qty) > 0.001"),
            expected="0", value_type="integer", table=spec.table))
    return out


# A posted ledger is recomputed from its sources in whole units of
# 10 ** -decimals, each amount rounded half away from zero, exactly as
# misata.stockflow posts it, so every sum and every comparison with a floor
# is exact integer arithmetic on both sides.

def _units_sql(expr: str, decimals: int) -> str:
    """``expr`` in whole units, NULL where it is missing or not a finite number."""
    return f"TRY_CAST(ROUND(TRY_CAST({expr} AS DOUBLE) * {float(10 ** decimals)!r}) AS BIGINT)"


def _time_sql(expr: str) -> str:
    return f"TRY_CAST({expr} AS TIMESTAMP)"


def _typed_where_sql(schema: SchemaConfig, table: str, where: dict[str, Any] | None,
               alias: str) -> str:
    """``where`` as a SQL condition on ``alias``, ``TRUE`` when there is none."""
    if not where:
        return "TRUE"
    return " AND ".join(_parent_condition(schema, table, column, value, alias)
                        for column, value in where.items())


def _posting_select(schema: SchemaConfig, spec: StockFlowIdentity, index: int,
                    fee_extras: bool) -> str:
    """One source's postings: entity ``k``, time ``t``, credit ``cr`` and debit ``db`` units.

    With ``fee_extras``, also the source index ``s``, the tie order ``tie``,
    the row's ``ref`` and whether it is an eligible fee trigger.
    """
    source = spec.sources[index]
    units = f"COALESCE({_units_sql(f'x.{quote_ident(source.amount_column)}', spec.decimals)}, 0)"
    credit, debit = {"in": (units, "0"), "out": ("0", units),
                     "signed": (f"GREATEST({units}, 0)", f"GREATEST(-{units}, 0)")}[
                         source.direction]
    key, time = f"x.{quote_ident(source.key)}", _time_sql(f"x.{quote_ident(source.time_column)}")
    columns = f"{key} AS k, {time} AS t, {credit} AS cr, {debit} AS db"
    if fee_extras:
        fee = spec.fee
        is_trigger = fee is not None and source.table == fee.trigger
        ref = f"x.{quote_ident(fee.trigger_id)}" if is_trigger and fee else "NULL"
        eligible = (f"({_typed_where_sql(schema, source.table, fee.where, 'x')}) "
                    f"AND {credit} - {debit} < 0") if is_trigger and fee else "FALSE"
        columns += f", {index} AS s, {ref} AS tie, {ref} AS ref, {eligible} AS eligible"
    return (f"SELECT {columns} FROM {quote_ident(source.table)} x "
            f"WHERE {key} IS NOT NULL AND {time} IS NOT NULL "
            f"AND {_typed_where_sql(schema, source.table, source.where, 'x')}")


def _postings_sql(schema: SchemaConfig, spec: StockFlowIdentity, *,
                  fee_extras: bool = False) -> str:
    skip = spec.fee.table if fee_extras and spec.fee is not None else None
    return " UNION ALL ".join(_posting_select(schema, spec, i, fee_extras)
                              for i, source in enumerate(spec.sources) if source.table != skip)


def _entity_units_sql(spec: StockFlowIdentity, column: str | None, fallback: str,
                      alias: str = "e") -> str:
    if not column:
        return fallback
    return f"COALESCE({_units_sql(f'{alias}.{quote_ident(column)}', spec.decimals)}, {fallback})"


def _posted_ledger_invariants(schema: SchemaConfig, spec: StockFlowIdentity) -> list[Invariant]:
    """A posted ledger matches its postings, opens at its entities' openings,
    leaves each entity its final balance, and charges exactly the fees its
    replayed balances call for."""
    base = f"{spec.table}.stock_flow"
    out = [Invariant(id=f"{base}.sources", kind="stock_flow_sources",
                     sql=_sources_sql(schema, spec), expected="0", value_type="integer",
                     table=spec.table),
           Invariant(id=f"{base}.opening",
                     kind="stock_flow_entity_opening" if spec.entity else "stock_flow_opening",
                     sql=_first_opening_sql(spec), expected="0", value_type="integer",
                     table=spec.table)]
    if spec.entity is not None and spec.entity.balance_column:
        out.append(Invariant(id=f"{base}.balance", kind="stock_flow_entity_balance",
                             sql=_entity_balance_sql(spec, spec.entity, spec.entity.balance_column),
                             expected="0", value_type="integer", table=spec.entity.table))
    if spec.fee is not None and spec.fee_source is not None:
        out.append(Invariant(id=f"{base}.fee", kind="stock_flow_fee",
                             sql=_fee_sql(schema, spec, spec.fee, spec.fee_source),
                             expected="0", value_type="integer", table=spec.fee.table))
    return out


def _sources_sql(schema: SchemaConfig, spec: StockFlowIdentity) -> str:
    """Ledger rows whose received or shipped differs from the period's postings by
    more than half a cent, plus postings in a period the ledger has no row for."""
    fmt = quote_literal("%Y-%m" if spec.period_unit == "month" else "%Y-%m-%d")
    scale = float(10 ** spec.decimals)
    ledger = (f"SELECT {quote_ident(spec.sku_column)} AS k, "
              f"CAST({quote_ident(spec.period_column)} AS VARCHAR) AS p, "
              f"{quote_ident(spec.received_column)} AS r, "
              f"{quote_ident(spec.shipped_column)} AS s FROM {quote_ident(spec.table)}")
    return (f"WITH posts AS ({_postings_sql(schema, spec)}), "
            f"flows AS (SELECT k, strftime(t, {fmt}) AS p, SUM(cr) / {scale!r} AS cr, "
            f"SUM(db) / {scale!r} AS db FROM posts GROUP BY 1, 2) "
            f"SELECT COUNT(*) FROM ({ledger}) l FULL OUTER JOIN flows f "
            f"ON f.k = l.k AND f.p = l.p "
            f"WHERE l.k IS NULL OR l.r IS NULL OR l.s IS NULL "
            f"OR ABS(l.r - COALESCE(f.cr, 0)) > 0.005 OR ABS(l.s - COALESCE(f.db, 0)) > 0.005")


def _first_opening_sql(spec: StockFlowIdentity) -> str:
    """Entities whose first ledger row does not open at their opening balance (zero without one)."""
    first = (f"SELECT {quote_ident(spec.sku_column)} AS k, {quote_ident(spec.open_column)} AS o, "
             f"ROW_NUMBER() OVER (PARTITION BY {quote_ident(spec.sku_column)} "
             f"ORDER BY CAST({quote_ident(spec.period_column)} AS VARCHAR)) AS n "
             f"FROM {quote_ident(spec.table)}")
    scale = float(10 ** spec.decimals)
    if spec.entity is None:
        return f"SELECT COUNT(*) FROM ({first}) l WHERE l.n = 1 AND (l.o IS NULL OR ABS(l.o) > 0.001)"
    opening = _entity_units_sql(spec, spec.entity.opening_column, "0")
    return (f"SELECT COUNT(*) FROM ({first}) l LEFT JOIN {quote_ident(spec.entity.table)} e "
            f"ON e.{quote_ident(spec.entity.key)} = l.k WHERE l.n = 1 "
            f"AND (l.o IS NULL OR ABS(l.o - {opening} / {scale!r}) > 0.001)")


def _entity_balance_sql(spec: StockFlowIdentity, entity: StockFlowEntity,
                        balance_column: str) -> str:
    """Entities whose balance is not their last closing, or their opening without rows."""
    scale = float(10 ** spec.decimals)
    last = (f"SELECT k, c FROM (SELECT {quote_ident(spec.sku_column)} AS k, "
            f"{quote_ident(spec.close_column)} AS c, ROW_NUMBER() OVER (PARTITION BY "
            f"{quote_ident(spec.sku_column)} ORDER BY CAST({quote_ident(spec.period_column)} "
            f"AS VARCHAR) DESC) AS n FROM {quote_ident(spec.table)}) WHERE n = 1")
    opening = _entity_units_sql(spec, entity.opening_column, "0")
    balance = f"e.{quote_ident(balance_column)}"
    return (f"SELECT COUNT(*) FROM {quote_ident(entity.table)} e LEFT JOIN ({last}) l "
            f"ON l.k = e.{quote_ident(entity.key)} WHERE e.{quote_ident(entity.key)} IS NOT NULL "
            f"AND ({balance} IS NULL OR ABS({balance} - COALESCE(l.c, {opening} / {scale!r})) "
            f"> 0.001)")


def _fee_entities_sql(schema: SchemaConfig, spec: StockFlowIdentity, fee: StockFlowFee) -> str:
    """Each posting entity's opening, floor and whether it may be charged, in units."""
    from misata.stockflow import amount_units

    floor = str(int(amount_units([fee.floor], spec.decimals)[0]))
    keys = "SELECT DISTINCT k FROM posts"
    if spec.entity is None:
        return f"SELECT k, 0 AS opening, {floor} AS floor, TRUE AS chargeable FROM ({keys}) ks"
    entity = quote_ident(spec.entity.table)
    key = quote_ident(spec.entity.key)
    chargeable = (f"ks.k IN (SELECT e.{key} FROM {entity} e "
                  f"WHERE {_typed_where_sql(schema, spec.entity.table, fee.entity_where, 'e')})")
    return (f"SELECT ks.k, {_entity_units_sql(spec, spec.entity.opening_column, '0')} AS opening, "
            f"{_entity_units_sql(spec, fee.floor_column, floor)} AS floor, "
            f"{chargeable} AS chargeable FROM ({keys}) ks LEFT JOIN {entity} e ON e.{key} = ks.k")


def _fee_sql(schema: SchemaConfig, spec: StockFlowIdentity, fee: StockFlowFee,
             posting: StockFlowSource) -> str:
    """Trigger debits charged other than exactly when their replayed balance calls
    for a fee, plus fee rows that do not post the fee at their trigger's entity and time.

    Every posting but the fee table's is replayed per entity in time order
    (credits first, then debits in the declared order, then sources order,
    then the trigger id), each fee straight after the debit it references. A
    debit is owed a fee only while its entity has been charged fewer than
    ``max_per_day`` fees that UTC day.
    """
    from misata.stockflow import amount_units

    fee_units = int(amount_units([fee.amount], spec.decimals)[0])
    trigger = next(i for i, s in enumerate(spec.sources) if s.table == fee.trigger)
    amount = f"COALESCE({_units_sql(f'f.{quote_ident(posting.amount_column)}', spec.decimals)}, 0)"
    fees = (f"SELECT f.{quote_ident(fee.reference_column)} AS ref, f.{quote_ident(posting.key)} "
            f"AS k, {_time_sql(f'f.{quote_ident(posting.time_column)}')} AS t, {amount} AS u "
            f"FROM {quote_ident(fee.table)} f")
    crossing = "" if fee.charge == "each" else " AND o.opening + l.run - l.net >= o.floor"
    capped = "" if fee.max_per_day is None else f" AND l.today < {int(fee.max_per_day)}"
    owed = f"(l.eligible AND o.chargeable AND o.opening + l.run < o.floor{crossing}{capped})"
    size = "ord" if fee.order == "high_to_low" else "-ord"
    order = f"t, ord < 0, CASE WHEN ord < 0 THEN {size} ELSE -ord END, s, tie, sub"
    return (
        f"WITH posts AS ({_postings_sql(schema, spec, fee_extras=True)}), "
        f"fees AS ({fees}), "
        f"triggers AS (SELECT * FROM posts WHERE s = {trigger}), "
        f"replay AS (SELECT k, t, cr - db AS net, cr - db AS ord, s, tie, ref, eligible, 0 AS sub "
        f"FROM posts UNION ALL SELECT x.k, x.t, -f.u, x.cr - x.db, x.s, x.tie, NULL, FALSE, 1 "
        f"FROM fees f JOIN triggers x ON x.ref = f.ref), "
        f"ledger AS (SELECT *, SUM(net) OVER (PARTITION BY k ORDER BY {order} "
        f"ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS run, "
        f"COUNT(*) FILTER (WHERE sub = 1) OVER (PARTITION BY k, CAST(t AS DATE) ORDER BY {order} "
        f"ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS today FROM replay), "
        f"entities AS ({_fee_entities_sql(schema, spec, fee)}), "
        f"charged AS (SELECT ref, COUNT(*) AS n FROM fees GROUP BY ref) "
        f"SELECT (SELECT COUNT(*) FROM ledger l JOIN entities o ON o.k = l.k "
        f"LEFT JOIN charged c ON c.ref = l.ref WHERE l.sub = 0 AND l.s = {trigger} "
        f"AND ({owed} IS DISTINCT FROM COALESCE(c.n, 0) > 0 OR COALESCE(c.n, 0) > 1)) "
        f"+ (SELECT COUNT(*) FROM fees f LEFT JOIN triggers x ON x.ref = f.ref "
        f"WHERE x.ref IS NULL OR f.k IS DISTINCT FROM x.k OR f.t IS DISTINCT FROM x.t "
        f"OR f.u <> {fee_units})")


def _time_grid_invariants(schema: "SchemaConfig") -> List[Invariant]:
    """Declared clocks: every value on its minute grid, in its hours, with no
    seconds when the grid says so."""
    disturbed = disturbed_columns(schema)
    if disturbed is None:
        return []
    out = []
    for spec in schema.time_grids:
        if (spec.table, spec.column) in disturbed:
            continue
        col = f"CAST({quote_ident(spec.column)} AS TIMESTAMP)"
        minute = f"(EXTRACT(hour FROM {col}) * 60 + EXTRACT(minute FROM {col}))"
        terms = [f"{minute} % {int(spec.minute_grid)} <> 0"]
        if spec.seconds == "zero":
            terms.append(f"EXTRACT(microseconds FROM {col}) <> 0")
        if spec.hours:
            lo, hi = spec.hours
            terms.append(f"EXTRACT(hour FROM {col}) < {int(lo)} OR EXTRACT(hour FROM {col}) >= {int(hi)}")
        out.append(Invariant(
            id=f"{spec.table}.{spec.column}.time_grid", kind="time_grid",
            sql=(f"SELECT COUNT(*) FROM {quote_ident(spec.table)} WHERE {col} IS NOT NULL "
                 f"AND ({' OR '.join(terms)})"),
            expected="0", value_type="integer", table=spec.table))
    return out


#: Passes that move a time and carry its ``after_column`` followers with it.
_GAP_CARRIERS = ("time_grids", "no_overlap", "parent_time ", "parent_end ")


def _gap_breaker(schema: "SchemaConfig", table: str, follower: str, base: str) -> str | None:
    """The pass that could change the gap from ``base`` to ``follower`` after it is drawn, or None.

    A pass rewriting the follower, other than a time grid that keeps it
    inside its gap, and a pass moving the base without carrying its
    followers both could.
    """
    from misata.composition import column_writers, row_rewriters

    writers = column_writers(schema, table)
    if "retention" in row_rewriters(schema, table):
        return "retention"
    rewrites = [w for w in writers.get(follower, []) if not w.startswith("time_grids")]
    if rewrites:
        return rewrites[0]
    return next((w for w in writers.get(base, []) if not w.startswith(_GAP_CARRIERS)), None)


def _after_column_skip(schema: "SchemaConfig", table: str, column: Any, base: Any,
                       disturbed: Optional[set]) -> str | None:
    """Why the gap from ``base`` to ``column`` is not certified, or None when it is."""
    params = column.distribution_params or {}
    if column.type not in ("date", "datetime") or base.type not in ("date", "datetime"):
        return f"{base.name} and {column.name} are not both dates or datetimes"
    if "max_date" in params:
        return f"the max_date clamp on {column.name} may hold it short of its gap"
    if disturbed is None:
        return "noise disturbs every column"
    dirty = sorted(name for name in (column.name, base.name) if (table, name) in disturbed)
    if dirty:
        return f"a dirt declaration disturbs {', '.join(dirty)}"
    breaker = _gap_breaker(schema, table, column.name, base.name)
    if breaker:
        return f"{breaker} rewrites {column.name} or moves {base.name} after the gap is drawn"
    return None


def _after_column_claims(schema: "SchemaConfig") -> tuple[List[Invariant], list[dict[str, str]]]:
    """Each ``after_column`` gap, from ``min_delta_days`` to ``max_delta_days``, and those left out.

    A ``date`` counts whole calendar days from its base's day; a
    ``datetime`` counts the elapsed time. A declared ``latest`` may shorten
    a gap down to zero, so only the order and the maximum are certified
    there. A gap a later pass could change is listed as skipped with the
    reason: a follower a dirt declaration or another pass rewrites, a base
    moved by a pass that does not carry its followers, or a ``max_date``
    clamp.
    """
    disturbed = disturbed_columns(schema)
    out: List[Invariant] = []
    skipped: list[dict[str, str]] = []
    for table in schema.tables:
        columns = {c.name: c for c in schema.get_columns(table.name)}
        for column in columns.values():
            params = column.distribution_params or {}
            base = columns.get(str(params.get("after_column") or ""))
            if base is None:
                continue
            claim = f"{table.name}.{column.name}.after_column"
            reason = _after_column_skip(schema, table.name, column, base, disturbed)
            if reason:
                skipped.append({"id": claim, "kind": "after_column_gap", "reason": reason})
                continue
            out.append(_after_column_invariant(claim, table.name, column, base))
    return out, skipped


def _after_column_invariant(claim: str, table: str, column: Any, base: Any) -> Invariant:
    params = column.distribution_params or {}
    low = 0 if params.get("latest") is not None else int(params.get("min_delta_days", 1))
    high = int(params.get("max_delta_days", 30))
    later, earlier = _time_sql(quote_ident(column.name)), _time_sql(quote_ident(base.name))
    if column.type == "date":
        gap = f"date_diff('day', CAST({earlier} AS DATE), CAST({later} AS DATE))"
        low_bound, high_bound = str(low), str(high)
    else:
        gap = f"(epoch_us({later}) - epoch_us({earlier}))"
        low_bound, high_bound = (str(low * 86_400_000_000), str(high * 86_400_000_000))
    return Invariant(
        id=claim, kind="after_column_gap",
        sql=(f"SELECT COUNT(*) FROM {quote_ident(table)} WHERE {later} IS NOT NULL "
             f"AND {earlier} IS NOT NULL AND ({gap} < {low_bound} OR {gap} > {high_bound})"),
        expected="0", value_type="integer", table=table)


def _temporal_invariants(schema: "SchemaConfig") -> List[Invariant]:
    """Temporal relationships: no child before its parent existed, and none
    after the parent's declared end, a date end covering its whole day."""
    from misata.intervals import end_is_whole_day

    disturbed = disturbed_columns(schema)
    if disturbed is None:
        return []
    out = []
    for rel in schema.relationships:
        if not (rel.parent_time and rel.child_time) or rel.child_time_table:
            continue
        if (rel.child_table, rel.child_time) in disturbed:
            continue
        child, parent = quote_ident(rel.child_table), quote_ident(rel.parent_table)
        pk, fk = quote_ident(rel.parent_key), quote_ident(rel.child_key)

        def at(alias: str, column: str) -> str:
            return f"CAST({alias}.{quote_ident(column)} AS TIMESTAMP)"

        outside = f"{at('c', rel.child_time)} < {at('p', rel.parent_time)}"
        kind = "temporal_eligibility"
        if rel.parent_end:
            end = at('p', rel.parent_end)
            if end_is_whole_day(schema, rel):
                end = f"{end} + INTERVAL 1 DAY"
                outside += f" OR {at('c', rel.child_time)} >= {end}"
            else:
                outside += f" OR {at('c', rel.child_time)} > {end}"
            kind = "temporal_containment"
        out.append(Invariant(
            id=f"{rel.parent_table}.{rel.parent_key}->{rel.child_table}.{rel.child_key}.{kind}",
            kind=kind,
            sql=f"SELECT COUNT(*) FROM {child} c JOIN {parent} p ON p.{pk} = c.{fk} WHERE {outside}",
            expected="0", value_type="integer", table=rel.child_table))
    return out


def _interval_invariants(schema: "SchemaConfig") -> List[Invariant]:
    """Timelines that never overlap, and resources never over capacity.

    Intervals are half-open, ``[start, end)``: one that ends at 10:00 and one
    that starts at 10:00 share no instant. At equal instants ends are counted
    before starts for the same reason.
    """
    out = []
    for timeline in schema.no_overlap:
        t, k = quote_ident(timeline.table), quote_ident(timeline.key)
        s, e = quote_ident(timeline.start), quote_ident(timeline.end)
        out.append(Invariant(
            id=f"{timeline.table}.{timeline.key}.no_overlap", kind="no_overlap",
            sql=(f"SELECT COUNT(*) FROM (SELECT s, MAX(e) OVER (PARTITION BY k ORDER BY s, e "
                 f"ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS prev FROM "
                 f"(SELECT {k} AS k, CAST({s} AS TIMESTAMP) AS s, CAST({e} AS TIMESTAMP) AS e "
                 f"FROM {t} WHERE {k} IS NOT NULL AND {s} IS NOT NULL AND {e} IS NOT NULL)) "
                 f"WHERE s < prev"),
            expected="0", value_type="integer", table=timeline.table))
    for spec in schema.capacity:
        rel = next((r for r in schema.relationships
                    if r.child_table == spec.table and r.child_key == spec.resource), None)
        if rel is None:
            continue
        t, res = quote_ident(spec.table), quote_ident(spec.resource)
        s, e = quote_ident(spec.start), quote_ident(spec.end)
        peaks = (f"WITH iv AS (SELECT {res} AS k, CAST({s} AS TIMESTAMP) AS s, "
                 f"CAST({e} AS TIMESTAMP) AS e FROM {t} WHERE {res} IS NOT NULL "
                 f"AND {s} IS NOT NULL AND {e} IS NOT NULL AND {e} > {s}), "
                 f"ev AS (SELECT k, s AS t, 1 AS d FROM iv UNION ALL SELECT k, e AS t, -1 AS d FROM iv), "
                 f"occ AS (SELECT k, SUM(d) OVER (PARTITION BY k ORDER BY t, d "
                 f"ROWS UNBOUNDED PRECEDING) AS o FROM ev), "
                 f"peak AS (SELECT k, MAX(o) AS m FROM occ GROUP BY k) ")
        if spec.capacity_column:
            sql = (peaks + f"SELECT COUNT(*) FROM peak JOIN {quote_ident(rel.parent_table)} p "
                   f"ON p.{quote_ident(rel.parent_key)} = peak.k "
                   f"WHERE peak.m > p.{quote_ident(spec.capacity_column)}")
        else:
            sql = peaks + f"SELECT COUNT(*) FROM peak WHERE m > {int(spec.capacity or 0)}"
        out.append(Invariant(
            id=f"{spec.table}.{spec.resource}.capacity", kind="capacity",
            sql=sql, expected="0", value_type="integer", table=spec.table))
    return out


def _event_where_sql(schema: "SchemaConfig", spec: Any, alias: str) -> str:
    """A window label's ``where`` as SQL over ``alias``, each value read as its column's type.

    The columns are typed by :func:`misata.windowlabels.where_columns`, as
    generation reads them; a ``where`` value list that is empty matches nothing.
    """
    from misata.windowlabels import where_columns, where_values

    columns = where_columns(schema, spec.event.table)
    terms = [_typed_condition(columns.get(column), column, values, alias) if values else "FALSE"
             for column, values in where_values(spec.event.where).items()]
    return "".join(f" AND {term}" for term in terms)


def _window_label_invariants(schema: "SchemaConfig") -> List[Invariant]:
    """Each window label is 1 exactly when an event falls in ``[t, t + window]``.

    The label is recomputed from the written rows: a row breaks it when its
    label is not the 1 or 0 that the existence of a qualifying event of the
    same entity in the closed window implies. A duration window compares
    times as timestamps in the verifier's UTC session; a numeric one as
    numbers. A missing label is a violation.
    """
    from misata.windowlabels import is_duration, window_sql

    def at(alias: str, column: str, temporal: bool) -> str:
        ref = f"{alias}.{quote_ident(column)}"
        return f"CAST({ref} AS TIMESTAMP)" if temporal else ref

    out = []
    for spec in schema.window_labels:
        event, temporal = spec.event, is_duration(spec.window)
        start = at("r", spec.time_column, temporal)
        exists = (f"SELECT 1 FROM {quote_ident(event.table)} e "
                  f"WHERE e.{quote_ident(event.entity_key)} = r.{quote_ident(spec.entity_key)} "
                  f"AND {at('e', event.time_column, temporal)} BETWEEN {start} "
                  f"AND {start} + {window_sql(spec.window)}{_event_where_sql(schema, spec, 'e')}")
        out.append(Invariant(
            id=f"{spec.table}.{spec.label_column}.window_label", kind="window_label",
            sql=(f"SELECT COUNT(*) FROM {quote_ident(spec.table)} r "
                 f"WHERE r.{quote_ident(spec.label_column)} IS DISTINCT FROM "
                 f"CASE WHEN EXISTS ({exists}) THEN 1 ELSE 0 END"),
            expected="0", value_type="integer", table=spec.table))
    return out


#: An invariant with the columns it reads, so a column another declaration
#: rewrites drops exactly the claims that depend on it.
_Claim = Tuple[Invariant, Set[str]]


def _claim(spec: Degradation, column: str, kind: str, rows: str, reads: set[str]) -> _Claim:
    """A degradation claim that no row of ``rows`` exists, under ``<table>.<column>.<kind>``."""
    return (Invariant(id=f"{spec.table}.{column}.{kind}", kind=kind,
                      sql=f"SELECT COUNT(*) FROM {rows}", expected="0",
                      value_type="integer", table=spec.table), reads)


def _bound_claims(spec: Degradation) -> list[_Claim]:
    """Bounded sensor responses: no reading below its floor or above its ceiling."""
    out = []
    for response in spec.responses:
        col = quote_ident(response.column)
        for kind, bound, operator in (("sensor_floor", response.floor, "<"),
                                      ("sensor_ceiling", response.ceiling, ">")):
            if bound is not None:
                out.append(_claim(spec, response.column, kind,
                                  f"{quote_ident(spec.table)} WHERE {col} {operator} "
                                  f"{float(bound)!r}", {response.column}))
    return out


def _lagged(spec: Degradation, column: str) -> str:
    """Each reading of ``column`` beside the unit's reading on the cycle before, as ``v, prev``."""
    return (f"(SELECT {column} AS v, LAG({column}) OVER (PARTITION BY "
            f"{quote_ident(spec.unit_column)} ORDER BY {quote_ident(spec.cycle_column)}) "
            f"AS prev FROM {quote_ident(spec.table)})")


def _last_cycle(spec: Degradation, column: str) -> str:
    """Each value of ``column`` with whether its row is the unit's last cycle, as ``v, last``."""
    cycle = quote_ident(spec.cycle_column)
    return (f"(SELECT {quote_ident(column)} AS v, {cycle} = MAX({cycle}) OVER (PARTITION BY "
            f"{quote_ident(spec.unit_column)}) AS last FROM {quote_ident(spec.table)})")


def _failure_mode_claims(spec: Degradation) -> list[_Claim]:
    """The failure mode is one of the declared modes on the last cycle and ``none`` before it.

    Not claimed when a declared mode is itself named ``none``, since its
    failure row would then read like a row before failure.
    """
    from misata.degradation import _resolve_modes

    modes = _resolve_modes(spec)[0]
    if not modes or "none" in modes or not spec.failure_mode_column:
        return []
    declared = ", ".join(quote_literal(mode) for mode in modes)
    return [_claim(spec, spec.failure_mode_column, "failure_mode",
                   f"{_last_cycle(spec, spec.failure_mode_column)} WHERE CASE WHEN last "
                   f"THEN v IS NULL OR CAST(v AS VARCHAR) NOT IN ({declared}) "
                   f"ELSE v IS DISTINCT FROM 'none' END",
                   {spec.unit_column, spec.cycle_column, spec.failure_mode_column})]


def _trajectory_claims(spec: Degradation) -> list[_Claim]:
    """The run-to-failure guarantees of one degradation.

    Every unit's cycles run 1, 2, ..., n with one row each (``cycle_sequence``);
    the failure label is 1 on the last cycle and 0 on every other
    (``failure_label``); remaining life is 0 on the failure row and positive
    before it (``rul_terminal``) and falls by exactly one per cycle
    (``rul_monotonic``), being the unit's realised life minus the cycle with
    or without repairs; the failure mode is named on the last cycle only
    (``failure_mode``); and a monotonic response never moves against its
    direction from one cycle to the next (``sensor_monotonic``).
    """
    table, cycle = quote_ident(spec.table), quote_ident(spec.cycle_column)
    rul, failure = quote_ident(spec.rul_column), quote_ident(spec.failure_column)
    keys = {spec.unit_column, spec.cycle_column}
    out = [
        _claim(spec, spec.cycle_column, "cycle_sequence",
               f"(SELECT COUNT(*) AS n, COUNT(DISTINCT {cycle}) AS d, MIN({cycle}) AS lo, "
               f"MAX({cycle}) AS hi FROM {table} GROUP BY {quote_ident(spec.unit_column)}) "
               f"WHERE d <> n OR lo <> 1 OR hi <> n", keys),
        _claim(spec, spec.failure_column, "failure_label",
               f"{_last_cycle(spec, spec.failure_column)} "
               f"WHERE v IS DISTINCT FROM CASE WHEN last THEN 1 ELSE 0 END",
               keys | {spec.failure_column}),
        _claim(spec, spec.rul_column, "rul_terminal",
               f"{table} WHERE CASE WHEN {failure} = 1 THEN {rul} IS DISTINCT FROM 0 "
               f"ELSE {rul} IS NULL OR {rul} <= 0 END",
               {spec.failure_column, spec.rul_column}),
        _claim(spec, spec.rul_column, "rul_monotonic",
               f"{_lagged(spec, rul)} WHERE prev IS NOT NULL AND v IS DISTINCT FROM prev - 1",
               keys | {spec.rul_column}),
        *_failure_mode_claims(spec),
    ]
    for response in spec.responses:
        if response.monotonic:
            against = "<" if response.at_failure >= response.baseline else ">"
            out.append(_claim(spec, response.column, "sensor_monotonic",
                              f"{_lagged(spec, quote_ident(response.column))} "
                              f"WHERE v {against} prev",
                              keys | {response.column}))
    return out


def degradation_rewrites(schema: SchemaConfig, spec: Degradation) -> dict[str, str]:
    """Each column ``spec`` writes that another declaration rewrites, with the reason.

    The writers are the ones :mod:`misata.composition` records for the
    table, plus the declarations that replace whole rows of it. Noise that
    touches every column rewrites all of them.
    """
    from misata.composition import column_writers, row_rewriters

    columns = sorted(spec.written_columns())
    if disturbed_columns(schema) is None:
        return {column: f"{column} is disturbed by noise on every column" for column in columns}
    writers = column_writers(schema, spec.table)
    rows = row_rewriters(schema, spec.table)
    out = {}
    for column in columns:
        names = list(dict.fromkeys([*writers.get(column, []), *rows]))
        if names:
            out[column] = f"{column} is rewritten by {' and '.join(names)}"
    return out


def _degradation_claims(schema: SchemaConfig) -> tuple[list[Invariant], list[dict[str, str]]]:
    """Every degradation's sensor bounds, then its trajectory, split into held and skipped.

    A claim reading a column another declaration rewrites after generation
    is skipped and named with the reason, rather than certified on data the
    degradation no longer owns.
    """
    rewrites = {id(spec): degradation_rewrites(schema, spec) for spec in schema.degradations}
    held: list[Invariant] = []
    skipped: list[dict[str, str]] = []
    for claims in (_bound_claims, _trajectory_claims):
        for spec in schema.degradations:
            for invariant, reads in claims(spec):
                reasons = [rewrites[id(spec)][c] for c in sorted(reads) if c in rewrites[id(spec)]]
                if reasons:
                    skipped.append({"id": invariant.id, "kind": invariant.kind,
                                    "table": invariant.table, "reason": "; ".join(reasons)})
                else:
                    held.append(invariant)
    return held, skipped


def skipped_claims(schema: SchemaConfig) -> list[dict[str, str]]:
    """The declared guarantees an attestation does not certify, each with the reason.

    A degradation's claims on a column another declaration rewrites after
    generation, a conditional ``min_children`` whose condition columns a
    dirt declaration disturbs, and every cascade, first child and
    ``after_column`` gap the rows cannot show are listed here instead of
    among the invariants.
    """
    return (_degradation_claims(schema)[1] + _min_children_claims(schema)[1]
            + _first_child_claims(schema)[1] + _cascade_claims(schema)[1]
            + _after_column_claims(schema)[1])


def derive_invariants(schema: "SchemaConfig") -> List[Invariant]:
    """Every invariant the schema's declarations imply, before any data exists.

    The aggregate and integrity checks are the evalpack's own derivation, so
    an attestation and an evalpack built from one schema can never disagree.
    Rate anchors are checked to the nearest row instead of at four decimals,
    and unique columns and row-level rules are added.
    """
    from misata.evalpack import derive_questions

    invariants: List[Invariant] = []
    for question in derive_questions(schema):
        if question.source.get("kind") == "rate_curve_anchor":
            continue
        value_type = _VALUE_TYPES[question.answer_type]
        places = question.round_decimals or 0
        invariants.append(Invariant(
            id=_invariant_id(question.source),
            kind=str(question.source.get("kind", "declared")),
            sql=question.gold_sql,
            expected=_expected_string(question.expected_answer, value_type, places),
            value_type=value_type,
            table=_question_table(question.source),
        ))
    invariants += _rate_invariants(schema)
    invariants += _unique_invariants(schema)
    invariants += _row_rule_invariants(schema)
    invariants += _cascade_claims(schema)[0]
    invariants += _min_children_claims(schema)[0]
    invariants += _max_children_claims(schema)
    invariants += _first_child_claims(schema)[0]
    invariants += _partition_invariants(schema)
    invariants += _graph_invariants(schema)
    invariants += _lifecycle_invariants(schema)
    invariants += _cross_table_bound_invariants(schema)
    invariants += _stock_flow_invariants(schema)
    invariants += _time_grid_invariants(schema)
    invariants += _after_column_claims(schema)[0]
    invariants += _temporal_invariants(schema)
    invariants += _interval_invariants(schema)
    invariants += _degradation_claims(schema)[0]
    invariants += _window_label_invariants(schema)

    seen: Dict[str, int] = {}
    unique_ids = []
    for invariant in invariants:
        count = seen.get(invariant.id, 0) + 1
        seen[invariant.id] = count
        unique_ids.append(invariant if count == 1 else
                          dataclasses.replace(invariant, id=f"{invariant.id}#{count}"))
    return unique_ids


# --------------------------------------------------------------------------- #
# Domain rules: bound by role, certified by name
# --------------------------------------------------------------------------- #

def rule_invariant(rendered: "RenderedRule") -> Invariant:
    """The invariant that a bound rule has no violating row."""
    return Invariant(id=rendered.invariant_id, kind=RULE_KIND, sql=rendered.violations_sql,
                     expected="0", value_type="integer", table=rendered.table)


def exercised_invariant(rendered: "RenderedRule") -> Invariant:
    """The companion invariant that a bound rule applies to at least one row."""
    return Invariant(id=f"{rendered.invariant_id}.exercised", kind=RULE_EXERCISED_KIND,
                     sql=rendered.exercised_sql, expected="0", value_type="integer",
                     table=rendered.table, comparator="gt")


def required_invariant(rendered: "RenderedRule", entry: Dict[str, Any]) -> Invariant:
    """The invariant that a rule the certificate requires to be exercised applies to some row.

    It observes 0 once the rule applies to a row and 1 otherwise, so a reader
    that knows nothing of the ``rules`` section still fails a certificate
    whose required rule was not exercised. When the data lacked a table or
    column the binding names (``entry`` has no ``exercised`` query) it is
    ``SELECT 1``.
    """
    sql = ("SELECT 1" if entry["exercised"] is None else
           f"SELECT CASE WHEN ({rendered.exercised_sql}) > 0 THEN 0 ELSE 1 END")
    return Invariant(id=f"{entry['id']}.required", kind=RULE_REQUIRED_KIND, sql=sql,
                     expected="0", value_type="integer", table=rendered.table)


def _checked(con: Any, invariant: Invariant) -> Dict[str, Any]:
    """``invariant`` run on ``con``, as the predicate entry the verifier re-checks."""
    observed, held = attestation_verify.evaluate(con, invariant.to_predicate("", False))
    return invariant.to_predicate(observed, held)


def _certified_rules(bindings: Sequence["RuleBinding"], taken: Set[str]) -> List["RenderedRule"]:
    """Each binding rendered against its rule, under the id it is certified by."""
    from misata.rules.loader import get_rule
    from misata.rules.render import certified, render

    return certified([render(get_rule(binding.rule, binding.version), binding)
                      for binding in bindings], taken)


def _rule_entry(con: Any, rendered: "RenderedRule"
                ) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    """Check one bound rule; return its ``rules`` entry and its violation invariant.

    The rule is ``not_exercised`` when the data lacks a bound table or column,
    or when its companion query counts no row; it then contributes no
    invariant. Both queries run through the verifier's own ``evaluate``, so
    the observed values recorded here are the ones ``verify.py`` recomputes.
    """
    import duckdb

    from misata.rules.evaluate import (
        NOT_APPLICABLE,
        conversion_reason,
        missing_bindings,
        missing_reason,
    )

    rule, certified_id = rendered.rule, rendered.invariant_id
    entry: Dict[str, Any] = {
        "id": certified_id, "rule": rule.id, "version": rule.version, "title": rule.title,
        "statement": rule.statement.strip(), "citation": rule.citation,
        "source": rendered.binding.source, "table": rendered.table,
        "status": "not_exercised", "reason": None, "invariant": None, "exercised": None,
    }
    missing = missing_bindings(con, rendered)
    if missing:
        entry["reason"] = missing_reason(missing)
        return entry, None
    entry["exercised"] = exercised = _checked(con, exercised_invariant(rendered))
    if exercised["observed"] in ("0", "null"):
        entry["reason"] = NOT_APPLICABLE
        return entry, None
    violations = _checked(con, rule_invariant(rendered))
    held = exercised["passed"] and violations["passed"]
    entry.update(status="passed" if held else "failed", invariant=certified_id)
    if not held:
        try:
            entry["reason"] = conversion_reason(con, rendered)
        except duckdb.Error:
            entry["reason"] = None
    return entry, violations


# --------------------------------------------------------------------------- #
# The Statement
# --------------------------------------------------------------------------- #

#: The DuckDB type each schema column type is read as when a row-format reader
#: would type it otherwise; text is read as ``VARCHAR`` (see ``_declared_type``).
_DECLARED_TYPES = {"int": "BIGINT", "foreign_key": "BIGINT", "float": "DOUBLE",
                   "date": "DATE", "datetime": "TIMESTAMP", "boolean": "BOOLEAN"}
_ROW_FORMATS = (".csv", ".tsv", ".json", ".jsonl")
_NUMERIC_TYPES = ("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT",
                  "USMALLINT", "UINTEGER", "UBIGINT", "UHUGEINT", "FLOAT", "DOUBLE", "DECIMAL")


def _type_family(sql_type: str) -> str:
    """``numeric``, ``temporal``, ``boolean`` or ``other``: what comparisons a type supports."""
    upper = sql_type.upper()
    if upper.startswith(_NUMERIC_TYPES):
        return "numeric"
    if upper.startswith(("DATE", "TIMESTAMP")):
        return "temporal"
    return "boolean" if upper == "BOOLEAN" else "other"


def _declared_type(column: Any) -> str | None:
    """The DuckDB type a schema column is read as, or ``None`` to read it as detected.

    Text, and a categorical column whose choices are all text, read as
    ``VARCHAR``: a reader would otherwise parse choices such as ``yes`` and
    ``no`` as booleans or ``001`` as a number, and no longer hold the
    declared values.
    """
    if column.type in _DECLARED_TYPES:
        return _DECLARED_TYPES[column.type]
    choices = (column.distribution_params or {}).get("choices")
    if column.type == "text" or (column.type == "categorical" and choices
                                 and all(isinstance(choice, str) for choice in choices)):
        return "VARCHAR"
    return None


def _schema_column_types(schema: SchemaConfig) -> dict[str, dict[str, str]]:
    """The DuckDB type each typed schema column is read as, by table."""
    return {table: {column.name: sql_type for column in columns
                    if (sql_type := _declared_type(column)) is not None}
            for table, columns in schema.columns.items()}


def _annotate_column_types(directory: Path, subjects: list[dict[str, Any]],
                           column_types: dict[str, dict[str, str]]) -> None:
    """Record ``columnTypes`` on each row-format subject its reader would mistype.

    A column is recorded when the type its reader detects supports other
    comparisons than its declared type, as a CSV column with no values is
    read as text, and every stored value that is neither null nor blank
    converts to the declared type. A column holding a value that does not
    convert is read as detected, so no stored value is replaced
    by null and a bound rule still sees and reports it. A subject whose
    columns all read as declared is left as it is.
    """
    for subject in subjects:
        path = directory / subject["name"]
        held = subject["annotations"]["tables"]
        declared = {column: sql_type for table in held
                    for column, sql_type in column_types.get(table, {}).items()}
        if not declared or path.suffix.lower() not in _ROW_FORMATS:
            continue
        detected = attestation_verify.detected_types(directory, path)
        mistyped = {column: sql_type for column, sql_type in declared.items()
                    if column in detected
                    and _type_family(detected[column]) != _type_family(sql_type)}
        failing = attestation_verify.unconverted(directory, path, mistyped) if mistyped else {}
        mistyped = {column: sql_type for column, sql_type in mistyped.items()
                    if not failing.get(column)}
        if mistyped:
            subject["annotations"]["columnTypes"] = mistyped


def _duckdb_tables(database: Path) -> list[str]:
    """The tables a DuckDB file holds, read without changing it."""
    import duckdb

    with duckdb.connect(str(database), read_only=True) as con:
        rows = con.execute("SELECT table_name FROM duckdb_tables()").fetchall()
    return [str(row[0]) for row in rows]


def _folder_tables(folder: Path, *, layout_folder: str | None = None) -> set[str]:
    """Stems of the table files and Parquet-part folders directly inside ``folder``.

    ``layout_folder`` names a sub-folder that holds tables rather than being
    one, so it is not listed itself.
    """
    if not folder.is_dir():
        return set()
    names: set[str] = set()
    for entry in folder.iterdir():
        if entry.name.startswith(".") or entry.name == layout_folder:
            continue
        if entry.is_file() and entry.suffix in TABLE_SUFFIXES:
            names.add(entry.stem)
        elif entry.is_dir() and next(entry.rglob("*.parquet"), None) is not None:
            names.add(entry.name)
    return names


def available_tables(directory: Path) -> list[str]:
    """Every table a data folder holds, in the layouts ``attest`` reads, sorted by name.

    A table is ``<table>.parquet``, ``.csv`` or ``.jsonl``, or a ``<table>/``
    folder of Parquet parts, in ``directory`` or its ``tables/`` folder, or a
    table inside ``data.duckdb``.
    """
    from misata.sinks import DUCKDB_FILE

    directory = Path(directory)
    names = _folder_tables(directory, layout_folder="tables") | _folder_tables(directory / "tables")
    database = directory / DUCKDB_FILE
    if database.is_file():
        names.update(_duckdb_tables(database))
    return sorted(names)


def _files_named(folder: Path, name: str) -> list[Path]:
    """``<name>.parquet``, ``.csv`` or ``.jsonl`` in ``folder`` (in that order), else its Parquet parts."""
    single = next((folder / f"{name}{s}" for s in TABLE_SUFFIXES
                   if (folder / f"{name}{s}").is_file()), None)
    if single is not None:
        return [single]
    parts = folder / name
    return sorted(parts.rglob("*.parquet")) if parts.is_dir() else []


def _spelling(folder: Path, name: str) -> str | None:
    """The table file or folder name in ``folder`` equal to ``name`` without regard to case."""
    if not folder.is_dir():
        return None
    entries = sorted(entry.stem if entry.is_file() else entry.name for entry in folder.iterdir()
                     if entry.is_dir() or entry.suffix in TABLE_SUFFIXES)
    return next((entry for entry in entries if entry.lower() == name.lower()), None)


def _table_files(directory: Path, name: str) -> list[Path]:
    """The files holding table ``name``, in ``directory`` before its ``tables/`` folder.

    An exact name is looked for in both folders first; then one that differs
    only in case, as DuckDB resolves identifiers that way.
    """
    folders = (directory, directory / "tables")
    for folder in folders:
        files = _files_named(folder, name)
        if files:
            return files
    for folder in folders:
        spelling = _spelling(folder, name)
        files = _files_named(folder, spelling) if spelling is not None else []
        if files:
            return files
    return []


def _table_sources(directory: Path, tables: List[str], *,
                   required: bool = True) -> List[Tuple[Path, List[str]]]:
    """Every file holding one of ``tables``, with the tables it holds.

    A table is ``<table>.parquet``, ``.csv`` or ``.jsonl`` (in that order), a
    ``<table>/`` folder of Parquet parts, which may be Hive-partitioned, in
    the directory or its ``tables/`` folder, or a table inside
    ``data.duckdb``; a name differing only in case is taken when no exact
    one exists. A table found nowhere is refused when ``required`` and left
    out otherwise.
    """
    from misata.sinks import DUCKDB_FILE

    sources: List[Tuple[Path, List[str]]] = []
    found: set = set()
    for name in tables:
        files = _table_files(directory, name)
        sources.extend((path, [name]) for path in files)
        if files:
            found.add(name)
    database = directory / DUCKDB_FILE
    if database.is_file() and len(found) < len(tables):
        held = {table.lower() for table in _duckdb_tables(database)}
        inside = [name for name in tables if name not in found and name.lower() in held]
        if inside:
            sources.append((database, inside))
            found.update(inside)
    missing = [name for name in tables if name not in found]
    if missing and required:
        raise AttestationError(
            f"no file for table(s) {', '.join(missing)} in {directory} or {directory / 'tables'}; "
            f"expected <table>.parquet, <table>.csv, a <table>/ folder of Parquet parts, "
            f"or {DUCKDB_FILE}"
        )
    return sorted(sources, key=lambda source: source[0].relative_to(directory).as_posix())


def spec_reference(schema: "SchemaConfig", spec_path: Optional[PathLike]) -> Dict[str, Any]:
    """The Statement's ``spec``: the spec file's digest, or the schema's canonical JSON digest."""
    if spec_path is not None:
        path = Path(spec_path)
        return {"name": path.name, "digest": {"sha256": attestation_verify.sha256_file(path)}}
    canonical = json.dumps(json.loads(schema.spec_json()), sort_keys=True,
                           separators=(",", ":"))
    return {"name": "schema.json",
            "digest": {"sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest()}}


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def dsse_envelope(payload: bytes) -> Dict[str, Any]:
    """An unsigned DSSE envelope around ``payload``; a signer fills ``signatures``."""
    return {
        "payloadType": PAYLOAD_TYPE,
        "payload": base64.b64encode(payload).decode("ascii"),
        "signatures": [],
    }


def attest(
    data_dir: PathLike,
    schema: "SchemaConfig",
    *,
    spec_path: Optional[PathLike] = None,
    write: bool = True,
    script_name: str = "verify.py",
    extra_invariants: Sequence[Invariant] = (),
    rules: Sequence["RuleBinding"] = (),
    require_exercised: bool = False,
) -> Attestation:
    """Check a written dataset against its schema and record the result.

    Args:
        data_dir:    Directory holding one ``<table>.parquet`` or ``<table>.csv``
                     per schema table, directly or in a ``tables/`` folder.
        schema:      The :class:`~misata.schema.SchemaConfig` that generated it.
        spec_path:   The schema file, when there is one; its bytes are hashed
                     into the Statement. Otherwise the schema's canonical JSON is.
        write:       Write the Statement, the DSSE envelope and the verifier.
        script_name: File name for the verifier, for directories that already
                     have a ``verify.py``.
        extra_invariants: Checks beyond what the schema implies, appended after
                     the derived ones; :func:`misata.experimental.solve` adds its solved
                     targets here.
        rules:       Domain rules bound to the data beyond those the schema
                     binds. The schema's own bindings (joins completed from
                     its relationships), then the rules its declarations
                     imply, then these are certified by name in the
                     predicate's ``rules`` section, in that order; an implied
                     rule one of them already binds to the same roles is
                     certified once, under that binding. The declarations
                     the schema's bindings compile into are checked as
                     invariants like any other declaration.
        require_exercised: Fail the certificate when a bound rule applies to
                     no row of the data, instead of only listing it.

    Returns:
        An :class:`Attestation`; ``.passed`` is True when every invariant holds.

    Raises:
        AttestationError: a schema table has no file, a file cannot be read
            (the message names it), or the schema declares nothing that can
            be checked and no rule is bound.
        RuleError: a binding names an unknown rule or version, does not fit
            the rule's roles and params, or leaves a join role that the
            schema's relationships cannot complete.
    """
    from misata.rules.binding import bound_rules
    from misata.rules.enforce import compile_rules

    compilation = compile_rules(schema) if schema.rules else None
    declared = compilation.schema if compilation and not compilation.conflicts else schema
    invariants = derive_invariants(declared) + list(extra_invariants)
    bindings = bound_rules(schema, extra=rules)
    if not invariants and not bindings:
        raise AttestationError(
            "the schema declares nothing to attest: add a relationship, a unique "
            "column, an outcome curve, a rate curve, group shares, a ledger or a "
            "domain rule"
        )
    return _certify(Path(data_dir), [t.name for t in schema.tables], invariants, bindings,
                    spec=spec_reference(schema, spec_path), seed=schema.seed,
                    require_exercised=require_exercised, write=write, script_name=script_name,
                    column_types=_schema_column_types(declared),
                    skipped=skipped_claims(declared))


def _certify(
    directory: Path,
    table_names: Sequence[str],
    invariants: Sequence[Invariant],
    bindings: Sequence["RuleBinding"],
    *,
    spec: Dict[str, Any],
    seed: Optional[int],
    require_exercised: bool,
    write: bool,
    script_name: str,
    column_types: dict[str, dict[str, str]] | None = None,
    skipped: Sequence[dict[str, str]] = (),
    observe: Optional[RuleObserver] = None,
) -> Attestation:
    """Pin the tables' files, check every invariant and bound rule on them, and record it.

    The invariants and rules run on one DuckDB connection over the pinned
    files, opened by the verifier's own ``connect`` (and so in UTC), so this
    certificate and a later ``verify.py`` run read the files identically.
    ``column_types`` gives each table's declared column types; a row-format
    file whose reader would type a column otherwise records them for both
    readers to apply. ``skipped`` names the declared guarantees left out of
    the certificate, each with its reason; the predicate lists them under
    ``skipped`` when there are any. ``observe``, when given, receives the
    open connection and each certified rule with its entry and violation
    invariant once every rule is checked, before anything is written; an
    exception it raises leaves nothing written.
    """
    import duckdb

    import misata

    subjects = [
        {"name": path.relative_to(directory).as_posix(),
         "digest": {"sha256": attestation_verify.sha256_file(path)},
         "annotations": {"tables": held}}
        for path, held in _table_sources(directory, list(table_names))
    ]
    try:
        _annotate_column_types(directory, subjects, column_types or {})
        con = attestation_verify.connect(directory, subjects)
    except duckdb.Error as exc:
        raise AttestationError(f"cannot read the data in {directory}: {exc}") from exc
    try:
        checked = [_checked(con, invariant) for invariant in invariants]
        rendered = _certified_rules(bindings, {invariant["id"] for invariant in checked})
        results = [(item, *_rule_entry(con, item)) for item in rendered]
        required = [_checked(con, required_invariant(item, entry)) for item, entry, _ in results
                    if require_exercised and entry["status"] == "not_exercised"]
        if observe is not None:
            observe(con, results)
    finally:
        con.close()
    entries = [entry for _, entry, _ in results]
    checked += [violations for _, _, violations in results if violations is not None]
    checked += required

    passed = all(c["passed"] for c in checked) and not any(
        e["status"] == "failed" or (require_exercised and e["status"] == "not_exercised")
        for e in entries)
    predicate: Dict[str, Any] = {
        "result": "PASSED" if passed else "FAILED",
        "spec": spec,
        "producer": {"name": "misata", "uri": f"pkg:pypi/misata@{misata.__version__}"},
        "seed": seed,
        "verifiedAt": _now(),
        "engine": {"name": "duckdb", "version": duckdb.__version__},
        "invariants": checked,
    }
    if entries:
        predicate["rules"] = entries
    if skipped:
        predicate["skipped"] = list(skipped)
    if require_exercised:
        predicate["requireExercised"] = True
    statement: Dict[str, Any] = {
        "_type": STATEMENT_TYPE,
        "subject": subjects,
        "predicateType": PREDICATE_TYPE,
        "predicate": predicate,
    }
    result = Attestation(directory=directory, statement=statement)
    if write:
        result.files = _write_certificate(directory, statement, script_name)
    return result


def _write_certificate(directory: Path, statement: Dict[str, Any],
                       script_name: str) -> Dict[str, Path]:
    """Write the Statement, its DSSE envelope and the verifier; return their paths."""
    payload = (json.dumps(statement, indent=2) + "\n").encode("utf-8")
    files = {
        "statement": directory / STATEMENT_FILE,
        "envelope": directory / DSSE_FILE,
        "verifier": directory / script_name,
    }
    files["statement"].write_bytes(payload)
    files["envelope"].write_text(
        json.dumps(dsse_envelope(payload), indent=2) + "\n", encoding="utf-8")
    files["verifier"].write_text(
        Path(attestation_verify.__file__).read_text(encoding="utf-8"), encoding="utf-8")
    return files


# --------------------------------------------------------------------------- #
# Exports: the same invariants in the formats data platforms already read
# --------------------------------------------------------------------------- #

ODCS_API_VERSION = "v3.2.0"
OPENLINEAGE_PRODUCER = "https://github.com/rasinmuhammed/misata"
_OPENLINEAGE_RUN_EVENT = "https://openlineage.io/spec/2-0-2/OpenLineage.json#/$defs/RunEvent"
_OPENLINEAGE_ASSERTIONS = ("https://openlineage.io/spec/facets/1-0-1/"
                           "DataQualityAssertionsDatasetFacet.json"
                           "#/$defs/DataQualityAssertionsDatasetFacet")
_CERTIFICATE_FACET = "https://misata.studio/attestation/openlineage/MisataCertificateFacet.json"

_ODCS_LOGICAL_TYPES = {
    "int": "integer", "foreign_key": "integer", "float": "number", "boolean": "boolean",
    "date": "date", "datetime": "timestamp", "text": "string", "categorical": "string",
}


def _odcs_rule(invariant: Dict[str, Any]) -> Dict[str, Any]:
    """An ODCS ``type: sql`` rule whose query returns a number to compare."""
    sql, expected = invariant["sql"], invariant["expected"]
    must_be: Union[int, float]
    if invariant["valueType"] == "boolean":
        query, must_be = f"SELECT CAST(({sql}) AS INTEGER)", 1 if expected == "true" else 0
    elif invariant["valueType"] == "string":
        query, must_be = f"SELECT CAST((({sql}) = {quote_literal(expected)}) AS INTEGER)", 1
    elif invariant["valueType"] == "integer":
        query, must_be = sql, int(expected)
    else:
        query, must_be = sql, float(expected)
    return {
        "id": invariant["id"].replace(".", "_").replace("->", "_to_").replace("#", "_"),
        "name": invariant["id"],
        "description": f"Misata declared {invariant['kind']}: expected {expected}.",
        "type": "sql",
        "query": query,
        "mustBe": must_be,
    }


def to_odcs(attestation: Attestation, schema: "SchemaConfig") -> Dict[str, Any]:
    """An Open Data Contract Standard contract that rechecks every invariant.

    One ``type: sql`` quality rule per invariant sits under its table, and a
    ``local`` server points at the attested files, so ``datacontract test``
    runs the same checks with DuckDB.
    """
    subjects = attestation.statement["subject"]
    suffix = Path(subjects[0]["name"]).suffix if subjects else ".parquet"
    folder = Path(subjects[0]["name"]).parent.as_posix() if subjects else "."
    rules: Dict[str, List[Dict[str, Any]]] = {}
    for invariant in attestation.invariants:
        rules.setdefault(invariant["table"], []).append(_odcs_rule(invariant))

    objects = []
    for table in schema.tables:
        properties = [
            {"name": c.name, "logicalType": _ODCS_LOGICAL_TYPES.get(c.type, "string")}
            for c in schema.get_columns(table.name)
        ]
        obj: Dict[str, Any] = {"name": table.name, "physicalName": table.name,
                               "logicalType": "object", "properties": properties}
        if rules.get(table.name):
            obj["quality"] = rules[table.name]
        objects.append(obj)

    predicate = attestation.statement["predicate"]
    return {
        "apiVersion": ODCS_API_VERSION,
        "kind": "DataContract",
        "id": f"misata-{predicate['spec']['digest']['sha256'][:16]}",
        "name": schema.name,
        "version": "1.0.0",
        "status": "active",
        "description": {
            "purpose": "Synthetic data generated by Misata from a declared schema.",
            "usage": f"Every quality rule restates an invariant from {STATEMENT_FILE}.",
        },
        "servers": [{
            "server": "local",
            "type": "local",
            "format": suffix.lstrip(".") or "parquet",
            "path": f"{folder}/{{model}}{suffix}" if folder != "." else f"./{{model}}{suffix}",
        }],
        "schema": objects,
    }


def to_openlineage(attestation: Attestation) -> Dict[str, Any]:
    """An OpenLineage ``RunEvent`` with a data-quality assertion per invariant.

    The standard ``dataQualityAssertions`` facet carries pass or fail; the
    ``misata_certificate`` facet carries the expected and observed values,
    the spec digest and the seed. The run id is derived from the Statement,
    so exporting the same attestation twice gives the same event.
    """
    statement = attestation.statement
    predicate = statement["predicate"]
    payload = json.dumps(statement, sort_keys=True).encode("utf-8")
    run_id = uuid.uuid5(uuid.NAMESPACE_URL, "misata:" + hashlib.sha256(payload).hexdigest())

    by_table: Dict[str, List[Dict[str, Any]]] = {}
    for invariant in attestation.invariants:
        by_table.setdefault(invariant["table"], []).append(invariant)

    inputs = []
    for subject in statement["subject"]:
        table = Path(subject["name"]).stem
        checks = by_table.get(table, [])
        inputs.append({
            "namespace": f"file://{attestation.directory.resolve().as_posix()}",
            "name": subject["name"],
            "facets": {
                "misata_certificate": {
                    "_producer": OPENLINEAGE_PRODUCER,
                    "_schemaURL": _CERTIFICATE_FACET,
                    "predicateType": statement["predicateType"],
                    "statement": STATEMENT_FILE,
                    "sha256": subject["digest"]["sha256"],
                    "specSha256": predicate["spec"]["digest"]["sha256"],
                    "seed": predicate["seed"],
                    "invariants": [{"id": c["id"], "expected": c["expected"],
                                    "observed": c["observed"]} for c in checks],
                },
            },
            "inputFacets": {
                "dataQualityAssertions": {
                    "_producer": OPENLINEAGE_PRODUCER,
                    "_schemaURL": _OPENLINEAGE_ASSERTIONS,
                    "assertions": [{"assertion": c["id"], "success": bool(c["passed"])}
                                   for c in checks],
                },
            },
        })

    return {
        "eventType": "COMPLETE",
        "eventTime": predicate["verifiedAt"],
        "producer": OPENLINEAGE_PRODUCER,
        "schemaURL": _OPENLINEAGE_RUN_EVENT,
        "run": {"runId": str(run_id), "facets": {}},
        "job": {"namespace": "misata", "name": "attest", "facets": {}},
        "inputs": inputs,
        "outputs": [],
    }
