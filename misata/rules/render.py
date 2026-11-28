"""Rendering a rule bound to a dataset into the SQL that checks it.

A rule's SQL names roles in braces. Binding maps each role to a table, a
column or the column pairs of a join; rendering replaces every placeholder in
one pass, with every bound name quoted by ``quote_ident`` and every parameter
value either a ``quote_literal`` string, a finite number or a whitelisted
interval. Nothing a binding supplies reaches the SQL as raw text, so a hostile
table name or parameter cannot change what a query does.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from misata.rules.model import (
    APPLIES_WHEN,
    PLACEHOLDER,
    ParamKind,
    Rule,
    RuleError,
    placeholder_problems,
    reference_problems,
)
from misata.schema import JoinBinding, RuleBinding
from misata.sqlutil import quote_ident, quote_literal

__all__ = ["PLACEHOLDER", "RenderedRule", "placeholder_problems", "render"]

# ASCII digits only: ``\d`` also matches other scripts' digits, which are not SQL.
_DURATION = re.compile(r"([0-9]+)(m|h|d)")
_INTERVAL_UNITS = {"m": "MINUTE", "h": "HOUR", "d": "DAY"}


@dataclass(frozen=True)
class RenderedRule:
    """A rule bound to concrete tables, with the SQL that checks it.

    ``table`` is the table bound to the rule's subject role; ``tables`` and
    ``columns`` list every table and ``(table, column)`` the binding names, in
    role order, so a caller can tell whether the data has them before running
    anything. ``invariant_id`` is the name the rule is certified under.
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


def _number(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{value!r} is not a number")
    if isinstance(value, int):
        return repr(int(value))
    if not math.isfinite(value):
        raise ValueError(f"{value!r} is not a finite number")
    return repr(float(value))


def _string(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{value!r} is not a string")
    return quote_literal(value)


def _string_list(value: Any) -> str:
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError(f"{value!r} is not a non-empty list of strings")
    return ", ".join(_string(item) for item in value)


def _window(value: Any) -> str:
    if isinstance(value, str):
        match = _DURATION.fullmatch(value)
        if match is None:
            raise ValueError(f"{value!r} is neither a number nor a duration such as "
                             f"30m, 24h or 7d")
        return f"INTERVAL {int(match.group(1))} {_INTERVAL_UNITS[match.group(2)]}"
    return _number(value)


_PARAM_RENDERERS: Dict[ParamKind, Callable[[Any], str]] = {
    "string": _string,
    "string_list": _string_list,
    "number": _number,
    "window": _window,
}


def _render_params(rule: Rule, binding: RuleBinding) -> Dict[str, str]:
    unknown = sorted(set(binding.params) - set(rule.params))
    if unknown:
        raise RuleError(f"rule {rule.key}: the binding sets undeclared params {unknown}")
    rendered: Dict[str, str] = {}
    for name, spec in rule.params.items():
        value = binding.params.get(name, spec.default)
        if value is None:
            raise RuleError(f"rule {rule.key}: param {name!r} has no value and no default")
        try:
            rendered[name] = _PARAM_RENDERERS[spec.kind](value)
        except ValueError as exc:
            raise RuleError(f"rule {rule.key}: {spec.kind} param {name!r}: {exc}") from exc
    return rendered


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


def _join_sql(rule: Rule, role: str, join: JoinBinding, from_table: str,
              to_table: str) -> str:
    left_table, right_table = _ident(rule, role, from_table), _ident(rule, role, to_table)
    return " AND ".join(f"{left_table}.{_ident(rule, role, left)} = "
                        f"{right_table}.{_ident(rule, role, right)}"
                        for left, right in join.on)


def _bind_roles(rule: Rule, binding: RuleBinding
                ) -> Tuple[Dict[str, str], Dict[str, str], List[Tuple[str, str]]]:
    """Each role's SQL, each table role's bound table, and every bound ``(table, column)``."""
    names = {role: value for role, value in binding.roles.items() if isinstance(value, str)}
    tables = {role: names[role] for role, spec in rule.roles.items() if spec.kind == "table"}
    sql: Dict[str, str] = {}
    columns: List[Tuple[str, str]] = []
    for role, spec in rule.roles.items():
        value = binding.roles[role]
        if isinstance(value, JoinBinding):
            from_table, to_table = tables[str(spec.from_)], tables[str(spec.to)]
            sql[role] = _join_sql(rule, role, value, from_table, to_table)
            for left, right in value.on:
                columns += [(from_table, left), (to_table, right)]
        else:
            sql[role] = _ident(rule, role, value)
            if spec.kind == "column":
                columns.append((tables[str(spec.table)], value))
    return sql, tables, columns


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
    roles, tables, columns = _bind_roles(rule, binding)
    params = _render_params(rule, binding)

    def substitute(sql: str, applies_when: str) -> str:
        def resolve(match: re.Match[str]) -> str:
            name, column = match.group(1), match.group(2)
            if column is not None:
                return f"{roles[name]}.{roles[column]}"
            if name.startswith("$"):
                return params[name[1:]]
            return applies_when if name == APPLIES_WHEN else roles[name]

        return PLACEHOLDER.sub(resolve, sql)

    guard = f"({substitute(rule.applies_when, '')})" if rule.applies_when else "TRUE"
    subject = rule.subject_role
    exercised = rule.exercised or f"SELECT COUNT(*) FROM {{{subject}}} WHERE {{{APPLIES_WHEN}}}"
    return RenderedRule(
        rule=rule,
        binding=binding,
        table=tables[subject],
        tables=_unique(list(tables.values())),
        columns=_unique(columns),
        violations_sql=substitute(rule.violations, guard),
        exercised_sql=substitute(exercised, guard),
        examples_sql=substitute(rule.examples, guard) if rule.examples else None,
        invariant_id=f"rule.{rule.key}[{tables[subject]}]",
    )
