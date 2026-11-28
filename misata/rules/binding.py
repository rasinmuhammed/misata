"""The domain rules a schema binds, each ready to render on its own.

A schema binds rules three ways. Declared and template bindings are written in
its ``rules`` list; a join role they leave unbound is completed from the one
relationship between the two tables it joins. Implied bindings are computed
from declarations that already make a rule hold by construction, such as a
stock flow chaining each period's opening to the previous closing. Implied
bindings only add what attestation certifies: they never feed generation and
never refuse a schema.

Every binding this module returns names each of its joins as explicit column
pairs, so a bindings document written from them checks data on its own,
without the schema's relationships.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Any

from misata.rules.model import Rule, RuleError
from misata.schema import (
    Degradation,
    JoinBinding,
    RuleBinding,
    SchemaConfig,
    SensorResponse,
    StockFlowIdentity,
)

__all__ = ["ImpliedRule", "bindings_document", "bound_rules", "complete_joins", "covers",
           "implied_bindings", "implied_rules"]

OPENING_EQUALS_PRIOR_CLOSING = "accounting.opening_equals_prior_closing"
NON_NEGATIVE = "physical.non_negative"


# --------------------------------------------------------------------------- #
# Joins from relationships
# --------------------------------------------------------------------------- #

def _relationship_keys(schema: SchemaConfig, from_table: str,
                       to_table: str) -> list[tuple[str, str]]:
    """The distinct ``(from column, to column)`` pairs of every relationship linking the tables.

    A relationship counts in either direction and each pair is oriented from
    ``from_table`` to ``to_table``; a self-referencing relationship reads
    child to parent.
    """
    pairs: list[tuple[str, str]] = []
    for rel in schema.relationships:
        if (rel.child_table, rel.parent_table) == (from_table, to_table):
            pairs.append((rel.child_key, rel.parent_key))
        elif (rel.parent_table, rel.child_table) == (from_table, to_table):
            pairs.append((rel.parent_key, rel.child_key))
    return list(dict.fromkeys(pairs))


def _join_from_relationship(schema: SchemaConfig, rule: Rule, role: str,
                            from_table: str, to_table: str) -> JoinBinding:
    """The join a single relationship between the two tables defines; refused otherwise."""
    pairs = _relationship_keys(schema, from_table, to_table)
    if len(pairs) == 1:
        return JoinBinding(keys=pairs)
    remedy = f"bind {role} with keys: [[<{from_table} column>, <{to_table} column>]]"
    if not pairs:
        raise RuleError(f"rule {rule.key}: no relationship links {from_table} and {to_table}, "
                        f"so join role {role!r} cannot be bound from one; {remedy}, or "
                        f"declare the relationship")
    listed = ", ".join(f"{from_table}.{left} = {to_table}.{right}" for left, right in pairs)
    raise RuleError(f"rule {rule.key}: {len(pairs)} relationships link {from_table} and "
                    f"{to_table} ({listed}), so join role {role!r} cannot be bound from "
                    f"them; {remedy} to name the one the rule means")


def complete_joins(schema: SchemaConfig, rule: Rule, binding: RuleBinding) -> RuleBinding:
    """``binding`` with each unbound join role bound from the schema's relationships.

    A join role is completed only when the binding names both of its tables;
    its keys come from the one relationship between them, in either
    direction, oriented from the role's ``from`` table to its ``to`` table.
    A join role whose tables are themselves unbound is left for rendering and
    feasibility to report.

    Raises:
        RuleError: naming both tables and the role, when no relationship or
            more than one links the two tables.
    """
    roles: dict[str, Any] = dict(binding.roles)
    for role, spec in rule.roles.items():
        if spec.kind != "join" or role in roles:
            continue
        from_table, to_table = roles.get(str(spec.from_)), roles.get(str(spec.to))
        if isinstance(from_table, str) and isinstance(to_table, str):
            roles[role] = _join_from_relationship(schema, rule, role, from_table, to_table)
    if roles == binding.roles:
        return binding
    completed: RuleBinding = binding.model_copy(update={"roles": roles})
    return completed


# --------------------------------------------------------------------------- #
# Bindings implied by declarations
# --------------------------------------------------------------------------- #

def _as_number(label: str) -> float | None:
    try:
        return float(label)
    except ValueError:
        return None


def _ascending(values: Sequence[Any]) -> bool:
    return all(earlier < later for earlier, later in pairwise(values))


def _periods_sort_in_order(periods: Sequence[Any]) -> bool:
    """Whether the declared period order is the order the labels sort in as values.

    The rule orders periods by value, while a stock flow chains them in
    declaration order. They agree when the labels are distinct and sort in
    declaration order as text and, when every label is a number (which a CSV
    reader may load as one), as numbers too.
    """
    labels = [str(period) for period in periods]
    numbers = [_as_number(label) for label in labels]
    if not _ascending(labels):
        return False
    return any(number is None for number in numbers) or _ascending(numbers)


@dataclass(frozen=True)
class ImpliedRule:
    """A rule binding a declaration implies, with that declaration and whether it is bound.

    ``basis`` names the declaration that makes the rule hold. ``omitted`` is
    ``None`` for a binding the schema implies, or says why the rule, though
    considered, does not hold in the form it states.
    """

    binding: RuleBinding
    basis: str
    omitted: str | None = None


def _stock_flow_rule(flow: StockFlowIdentity) -> ImpliedRule:
    """A stock flow chains opening to prior closing, which the accounting rule states.

    A flow whose period labels sort out of declaration order is omitted: the
    rule would read its chain in a different order than the one it holds in.
    """
    binding = RuleBinding(rule=OPENING_EQUALS_PRIOR_CLOSING, source="implied", roles={
        "ledger": flow.table, "entity": flow.sku_column, "period": flow.period_column,
        "opening": flow.open_column, "closing": flow.close_column,
    })
    basis = (f"{flow.table}: stock_flow {flow.open_column} = prior {flow.close_column} "
             f"per {flow.sku_column} over {flow.period_column}")
    omitted = (None if _periods_sort_in_order(flow.periods)
               else "period labels do not sort in declared order")
    return ImpliedRule(binding, basis, omitted)


def _stock_flow_rules(schema: SchemaConfig) -> list[ImpliedRule]:
    return [_stock_flow_rule(flow) for flow in schema.stock_flows]


def _floor_rule(spec: Degradation, response: SensorResponse,
                disturbed: set[tuple[str, str]] | None) -> ImpliedRule:
    """A sensor response floored at zero or above is never negative, as the physical rule states.

    A response whose column a declared disturbance (outliers, typos,
    missingness or late arrivals) is meant to break is omitted: the rule
    would fail on values planted there on purpose.
    """
    binding = RuleBinding(rule=NON_NEGATIVE, source="implied",
                          roles={"table": spec.table, "quantity": response.column})
    basis = f"{spec.table}: degradation response {response.column} floor={response.floor:g}"
    planted = disturbed is None or (spec.table, response.column) in disturbed
    return ImpliedRule(binding, basis, "declared noise disturbs the column" if planted else None)


def _floor_rules(schema: SchemaConfig) -> list[ImpliedRule]:
    from misata.attestation import disturbed_columns

    disturbed = disturbed_columns(schema)
    return [_floor_rule(spec, response, disturbed) for spec in schema.degradations
            for response in spec.responses
            if response.floor is not None and response.floor >= 0]


_IMPLIED_SOURCES: tuple[Callable[[SchemaConfig], list[ImpliedRule]], ...] = (
    _stock_flow_rules,
    _floor_rules,
)


def implied_rules(schema: SchemaConfig) -> list[ImpliedRule]:
    """Every rule ``schema``'s declarations were considered to imply, omitted ones included.

    Each binding has ``source="implied"``. They are computed on every call,
    never stored on the schema, and list in declaration order within each
    source.
    """
    return [implied for source in _IMPLIED_SOURCES for implied in source(schema)]


def implied_bindings(schema: SchemaConfig) -> list[RuleBinding]:
    """The rule bindings ``schema``'s declarations imply, each with ``source="implied"``."""
    return [implied.binding for implied in implied_rules(schema) if implied.omitted is None]


# --------------------------------------------------------------------------- #
# Everything a schema binds
# --------------------------------------------------------------------------- #

def covers(binding: RuleBinding, other: RuleBinding) -> bool:
    """Whether ``binding`` binds the same rule to the same roles as ``other``."""
    return binding.rule == other.rule and binding.roles == other.roles


def _completed(schema: SchemaConfig, binding: RuleBinding, strict: bool) -> RuleBinding | None:
    from misata.rules.loader import get_rule

    try:
        return complete_joins(schema, get_rule(binding.rule, binding.version), binding)
    except RuleError:
        if strict:
            raise
        return None


def bound_rules(schema: SchemaConfig, *, strict: bool = True,
                extra: Sequence[RuleBinding] = ()) -> list[RuleBinding]:
    """Every rule ``schema`` binds: its own bindings with joins completed, then implied ones.

    Declared and template bindings come first, in schema order; ``extra``,
    bindings supplied beside the schema, come last as given. An implied
    binding sits between them unless one of the others already binds the
    same rule to the same roles, so each is certified once. With
    ``strict=False`` a binding that cannot be completed is left out instead
    of refused, for audits that report only what can run.

    Raises:
        RuleError: when ``strict``, a binding names an unknown rule or
            version, or a join role cannot be completed from the schema's
            relationships.
    """
    completed = (_completed(schema, binding, strict) for binding in schema.rules)
    written = [binding for binding in completed if binding is not None]
    stated = written + list(extra)
    implied = [binding for binding in implied_bindings(schema)
               if not any(covers(own, binding) for own in stated)]
    return written + implied + list(extra)


def _document_entry(binding: RuleBinding) -> dict[str, Any]:
    roles = {role: {"keys": [list(pair) for pair in value.keys]}
             if isinstance(value, JoinBinding) else value
             for role, value in binding.roles.items()}
    entry: dict[str, Any] = {"rule": binding.rule}
    if binding.version is not None:
        entry["version"] = binding.version
    entry["roles"] = roles
    if binding.params:
        entry["params"] = dict(binding.params)
    return entry


def bindings_document(bindings: Sequence[RuleBinding]) -> dict[str, Any]:
    """``bindings`` as a ``{"rules": [...]}`` document for checking data on its own.

    Each entry keeps the rule, its pinned version, roles and params, with
    every join as explicit ``keys`` pairs; ``source`` is left out, since a
    document read back declares what it binds.
    """
    return {"rules": [_document_entry(binding) for binding in bindings]}
