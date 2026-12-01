"""Compiling bound rules into the declarations that make them hold.

A rule's ``enforce`` entries say how a Misata schema makes the rule true by
construction: a constraint, fields on a relationship, a lifecycle, a stock
flow, the floor and ceiling of a sensor response, or a window label. Before
generation each declared or template binding renders its entries with the
bound names and compiles each into the schema, either adding the declaration
or finding it already declared. A rule that no declaration can make hold, or
whose declaration contradicts one the schema already has, is refused with the
rule named: a declaration is honoured or refused, never quietly replaced.

Implied bindings are never compiled. They are read off declarations that
already make their rule hold, so they certify and never refuse.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from misata.feasibility import Conflict, InfeasibleSchema, checked_binding
from misata.rules.model import PLACEHOLDER, EnforceEntry, Rule, RuleError
from misata.rules.render import param_value
from misata.schema import (
    Constraint,
    JoinBinding,
    Lifecycle,
    Relationship,
    RuleBinding,
    SchemaConfig,
    SensorResponse,
    StockFlowEntity,
    StockFlowFee,
    StockFlowIdentity,
    StockFlowSource,
    Table,
    WindowLabel,
)

__all__ = [
    "COMPILERS",
    "Compilation",
    "CompiledRule",
    "Compiler",
    "EnforcementConflict",
    "compile_rules",
    "enforce_rules",
    "render_enforce_spec",
]

ADDED, SATISFIED = "added", "satisfied"
UNENFORCEABLE, ENFORCEMENT_CONFLICT = "rule_unenforceable", "rule_enforcement_conflict"
IMPLIED_SOURCE = "rule_source_implied"


class EnforcementConflict(Exception):
    """An enforce entry that cannot be compiled into the schema.

    ``kind`` is ``rule_unenforceable`` when no declaration can express the
    entry, or ``rule_enforcement_conflict`` when the schema already declares
    something the entry contradicts. ``where`` is the table concerned.
    """

    def __init__(self, kind: str, where: str, arithmetic: str, remedy: str) -> None:
        super().__init__(arithmetic)
        self.kind = kind
        self.where = where
        self.arithmetic = arithmetic
        self.remedy = remedy


@dataclass(frozen=True)
class CompiledRule:
    """One binding and what its rule compiled to, one line per declaration.

    ``added`` lists the declarations compiling put into the schema;
    ``satisfied`` lists those the schema already declared.
    """

    binding: RuleBinding
    rule: Rule
    added: tuple[str, ...]
    satisfied: tuple[str, ...]


@dataclass(frozen=True)
class Compilation:
    """A schema with its bound rules compiled in, each rule's result, and every refusal."""

    schema: SchemaConfig
    rules: tuple[CompiledRule, ...]
    conflicts: tuple[Conflict, ...]


#: Compiles one rendered enforce entry into the schema, in place. Returns
#: ``("added" | "satisfied", description)``; raises ``EnforcementConflict``.
Compiler = Callable[[SchemaConfig, dict[str, Any]], tuple[str, str]]


# --------------------------------------------------------------------------- #
# Rendering an entry under a binding
# --------------------------------------------------------------------------- #

def _role_name(rule: Rule, binding: RuleBinding, role: str) -> str:
    if role not in rule.roles:
        raise RuleError(f"rule {rule.key}: enforce placeholder {{{role}}} names no declared role")
    value = binding.roles.get(role)
    if value is None:
        raise RuleError(f"rule {rule.key}: role {role!r} is not bound")
    if isinstance(value, JoinBinding):
        raise RuleError(f"rule {rule.key}: join role {role!r} binds column pairs, not a name "
                        f"an enforce entry can use")
    return value


def _render_text(rule: Rule, binding: RuleBinding, text: str) -> Any:
    """A string field of an entry with its placeholders replaced.

    A string that is exactly ``{$param}`` becomes the param's value as it is
    (a list stays a list); every other placeholder is replaced by the bound
    name or the param's value as text.
    """
    whole = PLACEHOLDER.fullmatch(text)
    if whole and whole.group(2) is None and whole.group(1).startswith("$"):
        return param_value(rule, binding, whole.group(1)[1:])

    def resolve(match: re.Match[str]) -> str:
        name = match.group(1)
        if match.group(2) is not None:
            raise RuleError(f"rule {rule.key}: enforce placeholder {match.group(0)} qualifies "
                            f"a column, which only rule SQL can do")
        if not name.startswith("$"):
            return _role_name(rule, binding, name)
        value = param_value(rule, binding, name[1:])
        if isinstance(value, (list, tuple, dict)):
            raise RuleError(f"rule {rule.key}: param {name[1:]!r} is a list and can only "
                            f"stand alone in an enforce field")
        return str(value)

    return PLACEHOLDER.sub(resolve, text)


def _render_key(rule: Rule, binding: RuleBinding, key: Any) -> Any:
    """A mapping key with its placeholders replaced; it must stay a single name."""
    if not isinstance(key, str):
        return key
    rendered = _render_text(rule, binding, key)
    if not isinstance(rendered, str):
        raise RuleError(f"rule {rule.key}: enforce key {key!r} renders to a list, and a "
                        f"key must be a single name")
    return rendered


def _render_value(rule: Rule, binding: RuleBinding, value: Any) -> Any:
    if isinstance(value, str):
        return _render_text(rule, binding, value)
    if isinstance(value, dict):
        return {_render_key(rule, binding, key): _render_value(rule, binding, item)
                for key, item in value.items()}
    if isinstance(value, list):
        return [_render_value(rule, binding, item) for item in value]
    return value


def _entity_key(rule: Rule, binding: RuleBinding, spec: dict[str, Any]) -> str:
    """The entity table's key column, read from the one join role linking it to the ledger.

    The join's ledger-side column must be the stock flow's sku column, so the
    declaration links the same rows the rule's SQL joins.
    """
    ledger, entity = spec.get("table"), spec["entity"].get("table")
    joins = [role for role, role_spec in rule.roles.items() if role_spec.kind == "join"
             and {binding.roles.get(str(role_spec.from_)),
                  binding.roles.get(str(role_spec.to))} == {ledger, entity}]
    if len(joins) != 1:
        count = "no" if not joins else "more than one"
        raise RuleError(f"rule {rule.key}: the stock flow's entity {entity} names no key, and "
                        f"{count} join role links {ledger} and {entity}")
    role = joins[0]
    join = binding.roles[role]
    if not isinstance(join, JoinBinding):
        raise RuleError(f"rule {rule.key}: join role {role!r} is not bound to column pairs")
    if len(join.keys) != 1:
        raise RuleError(f"rule {rule.key}: join role {role!r} pairs {len(join.keys)} columns; a "
                        f"stock flow's entity is keyed by one column")
    left, right = join.keys[0]
    from_ledger = binding.roles.get(str(rule.roles[role].from_)) == ledger
    ledger_column, entity_column = (left, right) if from_ledger else (right, left)
    if ledger_column != spec.get("sku_column"):
        raise RuleError(f"rule {rule.key}: join role {role!r} links {ledger}.{ledger_column} to "
                        f"{entity}.{entity_column}, but the stock flow keys {ledger} by its sku "
                        f"column {spec.get('sku_column')!r}")
    return entity_column


def render_enforce_spec(entry: EnforceEntry, rule: Rule, binding: RuleBinding) -> dict[str, Any]:
    """``entry``'s spec with every placeholder resolved under ``binding``.

    ``{role}`` becomes the bound table or column name as written, since these
    are declaration fields, not SQL, in mapping keys as in values (a window
    label's ``where`` is keyed by a bound column); a whole-string
    ``{$param}`` becomes the param's value, validated as rendering validates
    it. A stock flow ``entity`` that names no ``key`` takes it from the join
    role linking the ledger to the entity table; an entry naming no ledger
    leaves the key to the stock flow it is found on.

    Raises:
        RuleError: naming the rule, when a placeholder names an unbound or
            undeclared role, a join role, or a param value the rule refuses,
            or when the entity key cannot be read off a single-column join.
    """
    spec: dict[str, Any] = _render_value(rule, binding, entry.spec)
    entity = spec.get("entity")
    if (entry.kind == "stock_flow" and "table" in spec and isinstance(entity, dict)
            and "key" not in entity):
        spec["entity"] = {**entity, "key": _entity_key(rule, binding, spec)}
    return spec


# --------------------------------------------------------------------------- #
# Describing declarations
# --------------------------------------------------------------------------- #

def _text(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_text(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{key}: {_text(item)}" for key, item in value.items()) + "}"
    return str(value)


def _fields_text(spec: dict[str, Any], skip: Sequence[str]) -> str:
    return ", ".join(f"{key}={_text(value)}" for key, value in spec.items() if key not in skip)


def _describe(kind: str, spec: dict[str, Any]) -> str:
    fields = _fields_text(spec, ("table", "name"))
    return f"{spec.get('table')}: {kind}" + (f" {fields}" if fields else "")


def _constraint_text(table: str, constraint: Constraint, spec: dict[str, Any]) -> str:
    if constraint.type == "inequality":
        return (f"{table}: inequality {constraint.column_a} {constraint.operator} "
                f"{constraint.column_b} ({constraint.action})")
    fields = _fields_text(spec, ("name", "type"))
    return f"{table}: {constraint.type}" + (f" {fields}" if fields else "")


# --------------------------------------------------------------------------- #
# Compilers
# --------------------------------------------------------------------------- #

def _unenforceable(where: str, arithmetic: str, remedy: str) -> EnforcementConflict:
    return EnforcementConflict(UNENFORCEABLE, where, arithmetic, remedy)


def _table(schema: SchemaConfig, name: Any, kind: str) -> Table:
    table = next((t for t in schema.tables if t.name == name), None)
    if table is None:
        raise _unenforceable(str(name), f"its {kind} entry names table {name!r}, which the "
                             f"schema does not declare", f"declare {name}, or bind the rule "
                             f"to one of the schema's tables")
    return table


def _known_fields(fields: Iterable[str], spec: dict[str, Any], kind: str, where: str) -> None:
    """Refuse an entry naming a field the declaration lacks, rather than drop it unread."""
    unknown = sorted(set(spec) - set(fields))
    if unknown:
        raise _unenforceable(where, f"its {kind} entry sets {', '.join(unknown)}, which a {kind} "
                             f"declaration does not have in this version of Misata",
                             "check the data against the rule with `misata check`, or declare "
                             "the property directly")


def _validated(model: type[BaseModel], data: dict[str, Any], kind: str, where: str) -> Any:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
                             for error in exc.errors())
        raise _unenforceable(where, f"its {kind} entry is not a valid {kind} declaration: "
                             f"{problems}", f"declare the {kind} on {where} directly") from exc


def _json(model: BaseModel, field: str) -> Any:
    return model.model_dump(mode="json", include={field})[field]


def _formula_of(schema: SchemaConfig, table: str, column: str | None) -> str | None:
    """The formula that computes ``table.column``, or None."""
    declared = next((c for c in schema.columns.get(table, []) if c.name == column), None)
    return (declared.distribution_params or {}).get("formula") if declared is not None else None


def _compile_constraint(schema: SchemaConfig, spec: dict[str, Any]) -> tuple[str, str]:
    """Append the constraint unless one equal to it on every field but ``name`` exists.

    A ``when_then`` whose column a formula computes is held by that formula,
    which runs after constraints: the constraint is not added, and the rule's
    own check certifies that the formula writes what the rule states.
    """
    fields = dict(spec)
    name = str(fields.pop("table", None))
    table = _table(schema, name, "constraint")
    _known_fields(Constraint.model_fields, fields, "constraint", name)
    candidate: Constraint = _validated(Constraint, fields, "constraint", name)
    text = _constraint_text(name, candidate, fields)
    if candidate.type == "when_then" and _formula_of(schema, name, candidate.then_column):
        return SATISFIED, f"{text}, written by the formula on {name}.{candidate.then_column}"
    plain = candidate.model_dump(mode="json", exclude={"name"})
    if any(c.model_dump(mode="json", exclude={"name"}) == plain for c in table.constraints):
        return SATISFIED, text
    table.constraints.append(candidate)
    return ADDED, text


_RELATIONSHIP_LOCATORS = ("parent_table", "child_table", "parent_key", "child_key")


def _relationship_index(schema: SchemaConfig, spec: dict[str, Any], where: str) -> int:
    given = [field for field in _RELATIONSHIP_LOCATORS if field in spec]
    found = [i for i, rel in enumerate(schema.relationships)
             if all(getattr(rel, field) == spec[field] for field in given)]
    link = f"{spec.get('parent_table')} -> {spec.get('child_table')}"
    if not found:
        raise _unenforceable(where, f"its relationship entry needs the relationship {link}, and "
                             f"no relationship links them", f"declare the relationship {link}")
    if len(found) > 1:
        raise _unenforceable(where, f"its relationship entry needs one relationship {link}, and "
                             f"{len(found)} link them", "name parent_key and child_key in the "
                             "entry, or declare the property on the relationship directly")
    return found[0]


def _relationship_conflict(where: str, link: str, field: str, current: Any,
                           wanted: Any) -> EnforcementConflict:
    return EnforcementConflict(
        ENFORCEMENT_CONFLICT, where,
        f"relationship {link} declares {field}={current!r}; the rule needs {field}={wanted!r}",
        f"bind the rule's roles to {current!r}, or change the relationship's {field}")


def _null_source(schema: SchemaConfig, table: str, column: str) -> str | None:
    """What can leave ``table.column`` empty, or ``None`` when nothing declared does."""
    declared = next((c for c in schema.columns.get(table, []) if c.name == column), None)
    if declared is not None and (declared.nullable
                                 or (declared.distribution_params or {}).get("null_rate")):
        return "it is nullable"
    for constraint in next((t.constraints for t in schema.tables if t.name == table), []):
        if (constraint.type == "when_then" and constraint.then_column == column
                and constraint.then == "null"):
            return f"constraint {constraint.name} empties it"
    for lifecycle in schema.lifecycles:
        if lifecycle.table == table and any(state.timestamp == column
                                            for state in lifecycle.states):
            return f"lifecycle {lifecycle.state_column} leaves it empty off its route"
    return None


def _parent_required_conflict(schema: SchemaConfig, spec: dict[str, Any]) -> \
        EnforcementConflict | None:
    """Why a relationship entry's ``parent_required`` column may be empty on a child's parent.

    The entry names a parent column the rule needs set on every parent a
    child points at. When a declaration of the finished schema (nullability,
    a ``when_then`` emptying it, a lifecycle timestamp) can leave it empty,
    the relationship must declare ``filters`` choosing the parents children
    may point at; otherwise the rule would fail on generated data, so the
    entry is refused.
    """
    required = spec.get("parent_required")
    where = str(spec.get("child_table"))
    if not required:
        return None
    current = schema.relationships[_relationship_index(schema, spec, where)]
    reason = _null_source(schema, current.parent_table, str(required))
    if current.filters or reason is None:
        return None
    link = f"{current.parent_table} -> {current.child_table}"
    return _unenforceable(
        where, f"the rule needs every {current.child_table} row's parent to have {required}, "
        f"and {current.parent_table}.{required} can be empty ({reason}) while relationship "
        f"{link} lets a child point at any parent",
        f"declare filters on relationship {link} that admit only parents with {required} "
        f"set (such as their status), or make {current.parent_table}.{required} always set")


def _ends_before(lifecycle: Lifecycle, earlier: str, later: str) -> bool:
    """Whether every route stamping ``later`` stamps ``earlier`` at a state before it.

    A lifecycle stamps a route's states in order, so on such a lifecycle
    ``earlier`` is set and no later than ``later`` wherever ``later`` is set.
    """
    stamped = {state.name: state.timestamp for state in lifecycle.states}
    routes = [path for state in lifecycle.state_names()
              for path, _ in lifecycle.routes_to(state)]
    reaching = [path for path in routes if any(stamped[s] == later for s in path)]
    for path in reaching:
        first = next(i for i, s in enumerate(path) if stamped[s] == later)
        if not any(stamped[s] == earlier for s in path[:first]):
            return False
    return bool(reaching)


def _earlier_end(schema: SchemaConfig, current: Relationship, field: str,
                 need: Any) -> str | None:
    """How ``current``'s own ``parent_end`` already ends children by ``need``, if it does.

    A child contained by an end its parent's lifecycle reaches before
    ``need`` on every route is contained by ``need`` too: an account that
    went quiet before it closed has no activity after it closed. That holds
    only while the lifecycle writes the earlier end last, so a later writer
    of it (missingness emptying it, a grid moving it) voids the argument.
    """
    from misata.composition import writers_after

    have = current.parent_end
    if field != "parent_end" or have is None or need is None:
        return None
    if writers_after(schema, current.parent_table, have, "lifecycle"):
        return None
    for lifecycle in schema.lifecycles:
        if lifecycle.table == current.parent_table and _ends_before(lifecycle, have, need):
            return (f"held by parent_end={have}, which lifecycle {lifecycle.name} "
                    f"stamps before {need} on every route")
    return None


def _compile_relationship(schema: SchemaConfig, spec: dict[str, Any]) -> tuple[str, str]:
    """Set each field of ``spec["set"]`` on the relationship it locates.

    A field at its default is set, one already equal is declared, and one
    holding anything else is a conflict, except a ``parent_end`` the
    parent's lifecycle reaches first (see ``_earlier_end``), which holds the
    rule as declared; nothing is changed unless every
    field fits. ``parent_required`` is checked once every binding has
    compiled (see ``_parent_required_conflict``).
    """
    where = str(spec.get("child_table"))
    _known_fields((*_RELATIONSHIP_LOCATORS, "set", "parent_required"), spec, "relationship",
                  where)
    updates = dict(spec.get("set") or {})
    _known_fields(Relationship.model_fields, updates, "relationship", where)
    index = _relationship_index(schema, spec, where)
    current: Relationship = schema.relationships[index]
    link = f"{current.parent_table} -> {current.child_table}"
    wanted: Relationship = _validated(Relationship, {**current.model_dump(), **updates},
                                      "relationship", where)
    changed, earlier = [], []
    for field in updates:
        have, need = getattr(current, field), getattr(wanted, field)
        if have == need:
            continue
        held = _earlier_end(schema, current, field, need)
        if held is not None:
            earlier.append(held)
            continue
        if have != Relationship.model_fields[field].get_default(call_default_factory=True):
            raise _relationship_conflict(where, link, field, have, need)
        changed.append(field)
    text = f"{where}: relationship {link}" + (f" {_fields_text(updates, ())}" if updates else "")
    if not changed:
        return SATISFIED, "; ".join([text, *earlier])
    wanted = wanted.model_copy(update={"parent_end": current.parent_end}) if earlier else wanted
    schema.relationships[index] = wanted
    return ADDED, text


def _known_nested(nested: dict[str, type[BaseModel]], spec: dict[str, Any], kind: str,
                  where: str) -> None:
    """Refuse a nested object (an entity, each source) naming a field its model lacks."""
    for field, model in nested.items():
        value = spec.get(field)
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, dict):
                _known_fields(model.model_fields, item, f"{kind} {field}", where)


def _merged(existing: BaseModel, spec: dict[str, Any], nested: dict[str, type[BaseModel]]
            ) -> dict[str, Any]:
    """``existing`` with the entry's fields over it; a nested object merges field by field."""
    merged = {**existing.model_dump(), **spec}
    for field in nested:
        have, need = getattr(existing, field, None), spec.get(field)
        if isinstance(have, BaseModel) and isinstance(need, dict):
            merged[field] = {**have.model_dump(), **need}
    return merged


_CONDITIONS = ("where", "entity_where")


def _as_conditions(value: Any) -> Any:
    """``value`` with every ``where`` mapping's values as lists, so ``x`` reads as ``[x]``.

    A condition value matches the same rows alone or as a list of one, so the
    two spellings compare equal.
    """
    if isinstance(value, list):
        return [_as_conditions(item) for item in value]
    if not isinstance(value, dict):
        return value
    out = {key: _as_conditions(item) for key, item in value.items()}
    for key in _CONDITIONS:
        if isinstance(out.get(key), dict):
            out[key] = {column: item if isinstance(item, list) else [item]
                        for column, item in out[key].items()}
    return out


def _compared(model: BaseModel, field: str, unordered: tuple[str, ...]) -> Any:
    """``field`` of ``model`` as compared: a list in ``unordered`` as a sorted multiset.

    Conditions compare by the values they accept (see ``_as_conditions``).
    """
    value = _as_conditions(_json(model, field))
    if field in unordered and isinstance(value, list):
        return sorted(_text(item) for item in value)
    return value


def _declaration_compiler(attr: str, model: type[BaseModel], kind: str,
                          identity: tuple[str, ...],
                          nested: dict[str, type[BaseModel]] | None = None,
                          unordered: tuple[str, ...] = ()) -> Compiler:
    """A compiler for one declaration per ``identity`` (its table, or table and state column).

    The declaration is added when none with that identity exists, declared
    when the existing one matches on every field the entry names, and a
    conflict otherwise. A ``nested`` object compares only on the fields the
    entry names in it, and an ``unordered`` list compares as a set of items.
    """
    nested = nested or {}

    def compile_entry(schema: SchemaConfig, spec: dict[str, Any]) -> tuple[str, str]:
        where = str(spec.get("table"))
        _table(schema, spec.get("table"), kind)
        _known_fields(model.model_fields, spec, kind, where)
        _known_nested(nested, spec, kind, where)
        declared: list[Any] = getattr(schema, attr)
        existing = next((d for d in declared
                         if all(getattr(d, field) == spec.get(field) for field in identity)), None)
        text = _describe(kind, spec)
        if existing is None:
            declared.append(_validated(model, spec, kind, where))
            return ADDED, text
        wanted = _validated(model, _merged(existing, spec, nested), kind, where)
        differing = [field for field in spec if field != "name"
                     and _compared(wanted, field, unordered) != _compared(existing, field, unordered)]
        if differing:
            listed = ", ".join(f"{field}={_text(_json(existing, field))} (the rule needs "
                               f"{_text(_json(wanted, field))})" for field in differing)
            raise EnforcementConflict(ENFORCEMENT_CONFLICT, where,
                                      f"the {kind} on {where} declares {listed}",
                                      f"bind the rule's roles to the declared {kind}, or change "
                                      f"the {kind} to what the rule needs")
        return SATISFIED, text

    return compile_entry


_compile_lifecycle = _declaration_compiler("lifecycles", Lifecycle, "lifecycle",
                                           ("table", "state_column"))
_compile_ledger = _declaration_compiler(
    "stock_flows", StockFlowIdentity, "stock_flow", ("table",),
    nested={"entity": StockFlowEntity, "fee": StockFlowFee, "sources": StockFlowSource},
    unordered=("sources",))


def _named_table(spec: dict[str, Any], field: str) -> Any:
    value = spec.get(field)
    return value.get("table") if isinstance(value, dict) else None


def _posts(flow: StockFlowIdentity, sources: list[Any], fee: Any, entity: Any) -> bool:
    """Whether ``flow`` posts every named source, through the named fee and entity tables."""
    posted = {source.table for source in flow.sources}
    return (all(table in posted for table in sources)
            and (fee is None or (flow.fee is not None and flow.fee.table == fee))
            and (entity is None or (flow.entity is not None and flow.entity.table == entity)))


def _declares(flow: StockFlowIdentity, spec: dict[str, Any]) -> bool:
    """Whether ``flow``'s entity and fee hold every value the entry names for them."""
    for field in ("entity", "fee"):
        named, declared = spec.get(field), getattr(flow, field)
        if isinstance(named, dict) and (declared is None or any(
                getattr(declared, key, None) != value for key, value in named.items())):
            return False
    return True


def _posting_ledger(schema: SchemaConfig, spec: dict[str, Any]) -> str:
    """The ledger table of the one stock flow posting what an entry naming no ledger names.

    A rule about an account and what posts to it (its balance, its fees)
    holds through the ledger that posts them, whatever the ledger is called,
    so the entry names the tables it needs and the stock flow is found by
    them. When several do, the one whose entity and fee already hold the
    values the entry names is meant. A ledger cannot be added without a
    table to post into, so none is a refusal, and so is more than one.
    """
    sources = [str(source.get("table")) for source in spec.get("sources") or []
               if isinstance(source, dict)]
    fee, entity = _named_table(spec, "fee"), _named_table(spec, "entity")
    named = [*sources, *([f"fee {fee}"] if fee else []),
             *([f"entity {entity}"] if entity else [])]
    where = str(fee or entity or (sources[0] if sources else "stock_flows"))
    posting = [flow for flow in schema.stock_flows
               if flow.sourced and _posts(flow, sources, fee, entity)]
    if len(posting) > 1:
        posting = [flow for flow in posting if _declares(flow, spec)] or posting
    found = [flow.table for flow in posting]
    if len(found) == 1:
        return found[0]
    wanted = ", ".join(named) or "nothing"
    if not found:
        raise _unenforceable(where, f"its stock_flow entry names no ledger, and no stock flow "
                             f"posts {wanted}", f"declare a stock flow posted from {wanted}, "
                             "with a ledger table to post into")
    raise _unenforceable(where, f"its stock_flow entry names no ledger, and {len(found)} stock "
                         f"flows post {wanted} ({', '.join(found)})",
                         f"single out one ledger: declare on it alone the values the rule "
                         f"names ({_named_values(spec)}); as declared, "
                         f"{'; '.join(_declared_values(flow, spec) for flow in posting)}")


def _named_values(spec: dict[str, Any]) -> str:
    """The entity and fee values an entry names, as ``entity.balance_column=balance``."""
    return ", ".join(f"{field}.{key}={_text(value)}" for field in ("entity", "fee")
                     if isinstance(spec.get(field), dict)
                     for key, value in spec[field].items()) or "none"


def _declared_values(flow: StockFlowIdentity, spec: dict[str, Any]) -> str:
    """What ``flow`` declares for each entity and fee field the entry names."""
    values = [f"{field}.{key}={_text(getattr(getattr(flow, field), key, None))}"
              for field in ("entity", "fee") if isinstance(spec.get(field), dict)
              for key in spec[field]]
    return f"{flow.table} has {', '.join(values) or 'no entity or fee'}"


def _compile_stock_flow(schema: SchemaConfig, spec: dict[str, Any]) -> tuple[str, str]:
    """Compile a stock flow entry; one naming no ledger is held by the ledger posting its tables."""
    if "table" not in spec:
        spec = {"table": _posting_ledger(schema, spec), **spec}
    return _compile_ledger(schema, spec)

_SENSOR_BOUNDS = ("floor", "ceiling")


def _sensor_response(schema: SchemaConfig, table: str, column: Any) -> tuple[Any, int]:
    """The degradation writing ``table.column`` as a sensor response, and the response's index."""
    for degradation in schema.degradations:
        if degradation.table != table:
            continue
        for index, response in enumerate(degradation.responses):
            if response.column == column:
                return degradation, index
    raise _unenforceable(table, f"its sensor_bound entry bounds {table}.{column}, and no "
                         f"degradation declares {column} as a sensor response of {table}",
                         f"declare {column} as a sensor response of the degradation on "
                         f"{table}, or check the data with `misata check`")


def _looser_bounds(current: SensorResponse, wanted: SensorResponse,
                   names: Iterable[str]) -> list[str]:
    """The bounds ``current`` declares that admit readings ``wanted`` excludes.

    Bounds are compared where readings land, on the rounding grid: a declared
    floor at or above the rule's floor, or a ceiling at or below its ceiling,
    already holds the rule. An unset bound is not looser; it is set instead.
    """
    have, need = current.rounded_bounds(), wanted.rounded_bounds()
    looser = []
    for name in names:
        index = _SENSOR_BOUNDS.index(name)
        declared, required = have[index], need[index]
        if declared is None or required is None:
            continue
        if (declared < required) if name == "floor" else (declared > required):
            looser.append(name)
    return looser


def _compile_sensor_bound(schema: SchemaConfig, spec: dict[str, Any]) -> tuple[str, str]:
    """Set the floor or ceiling the entry names on the sensor response it locates.

    A bound left unset is set. A declared bound at least as strict as the
    entry's already holds the rule and is kept; a looser one is a conflict.
    A bound that would exclude the response's own baseline or failure reading
    is a conflict too, since the response could no longer run between them.
    """
    where = str(spec.get("table"))
    _known_fields(("table", "column", *_SENSOR_BOUNDS), spec, "sensor_bound", where)
    bounds = {name: spec[name] for name in _SENSOR_BOUNDS if name in spec}
    if not bounds:
        raise _unenforceable(where, "its sensor_bound entry sets neither floor nor ceiling",
                             "check the data against the rule with `misata check`")
    column = spec.get("column")
    degradation, index = _sensor_response(schema, where, column)
    current: SensorResponse = degradation.responses[index]
    wanted: SensorResponse = _validated(SensorResponse, {**current.model_dump(), **bounds},
                                        "sensor_bound", where)
    looser = _looser_bounds(current, wanted, bounds)
    if looser:
        listed = ", ".join(f"{name}={getattr(current, name):g} (the rule needs "
                           f"{name}={getattr(wanted, name):g})" for name in looser)
        raise EnforcementConflict(ENFORCEMENT_CONFLICT, where,
                                  f"the sensor response {column} on {where} declares {listed}",
                                  f"bind the rule to another quantity, or tighten the "
                                  f"response's {' and '.join(looser)} to what the rule needs")
    text = _describe("sensor_bound", spec)
    unset = {name: value for name, value in bounds.items() if getattr(current, name) is None}
    if not unset:
        return SATISFIED, text
    bounded: SensorResponse = _validated(SensorResponse, {**current.model_dump(), **unset},
                                         "sensor_bound", where)
    outside = bounded.readings_outside_bounds()
    if outside:
        raise EnforcementConflict(ENFORCEMENT_CONFLICT, where,
                                  f"the sensor response {column} on {where}: {'; '.join(outside)}",
                                  "bind the rule to a quantity whose readings it admits, or "
                                  "change the response's baseline and at_failure")
    degradation.responses[index] = bounded
    return ADDED, text


def _compile_window_label(schema: SchemaConfig, spec: dict[str, Any]) -> tuple[str, str]:
    """Add the window label, or find it declared, keyed by its table and label column.

    A declared label equal to the entry's but for how values are spelled (a
    window of 24 or 24.0, an event value 1 or ``"1"``) already holds the
    rule; one that differs in anything else is a conflict.
    """
    from misata.windowlabels import same_window_label

    where = str(spec.get("table"))
    _table(schema, where, "window_label")
    _known_fields(WindowLabel.model_fields, spec, "window_label", where)
    wanted: WindowLabel = _validated(WindowLabel, spec, "window_label", where)
    text = _describe("window_label", spec)
    existing = next((label for label in schema.window_labels
                     if (label.table, label.label_column) == (wanted.table, wanted.label_column)),
                    None)
    if existing is None:
        schema.window_labels.append(wanted)
        return ADDED, text
    if same_window_label(existing, wanted):
        return SATISFIED, text
    declared = _json(existing, "window"), _text(_json(existing, "event"))
    raise EnforcementConflict(
        ENFORCEMENT_CONFLICT, where,
        f"the window label {wanted.label_column} on {where} declares window={declared[0]} "
        f"and event={declared[1]} (the rule needs window={_json(wanted, 'window')} and "
        f"event={_text(_json(wanted, 'event'))})",
        "bind the rule's roles and params to the declared window label, or change the "
        "window label to what the rule needs")


#: Enforce kinds and the compilers that declare them; a kind with no entry
#: here is refused as unenforceable.
COMPILERS: dict[str, Compiler] = {
    "constraint": _compile_constraint,
    "relationship": _compile_relationship,
    "lifecycle": _compile_lifecycle,
    "stock_flow": _compile_stock_flow,
    "sensor_bound": _compile_sensor_bound,
    "window_label": _compile_window_label,
}

#: Kinds whose declarations carry a ``name``; compiled ones are named after the rule.
_NAMED_KINDS = ("constraint", "lifecycle")


# --------------------------------------------------------------------------- #
# Compiling a schema
# --------------------------------------------------------------------------- #

def _check_instead(rule: Rule) -> str:
    return (f"check data against {rule.id} with `misata check`, or declare the property "
            f"directly and remove the binding")


def _compile_entry(schema: SchemaConfig, rule: Rule, binding: RuleBinding, entry: EnforceEntry,
                   where: str) -> tuple[str, str]:
    compiler = COMPILERS.get(entry.kind)
    if compiler is None:
        raise _unenforceable(where, f"it is enforced by a {entry.kind} declaration, which this "
                             f"version of Misata cannot compile", _check_instead(rule))
    try:
        spec = render_enforce_spec(entry, rule, binding)
    except RuleError as exc:
        raise _unenforceable(where, str(exc), _check_instead(rule)) from exc
    if entry.kind in _NAMED_KINDS:
        spec.setdefault("name", f"rule:{rule.id}")
    return compiler(schema, spec)


def _compile_binding(schema: SchemaConfig, rule: Rule,
                     binding: RuleBinding) -> tuple[CompiledRule, list[Conflict]]:
    subject = binding.roles.get(rule.subject_role)
    where = subject if isinstance(subject, str) else "rules"
    declarations = [f"rules: {rule.key}"]
    if not rule.enforce:
        return CompiledRule(binding, rule, (), ()), [Conflict(
            UNENFORCEABLE, where, declarations,
            f"{rule.key} has no enforce entry: no Misata declaration makes it hold",
            _check_instead(rule))]
    added: list[str] = []
    satisfied: list[str] = []
    conflicts: list[Conflict] = []
    for entry in rule.enforce:
        try:
            status, text = _compile_entry(schema, rule, binding, entry, where)
        except EnforcementConflict as exc:
            conflicts.append(Conflict(exc.kind, exc.where, declarations,
                                      f"{rule.key}: {exc.arithmetic}", exc.remedy))
            continue
        (added if status == ADDED else satisfied).append(text)
    return CompiledRule(binding, rule, tuple(added), tuple(satisfied)), conflicts


def compile_rules(schema: SchemaConfig) -> Compilation:
    """``schema`` with every declared and template binding compiled into declarations.

    Pure: the result holds a deep copy and ``schema`` is left as it was.
    Bindings compile in schema order and each rule's entries in pack order,
    so the same schema always compiles to the same declarations in the same
    order. A binding marked ``implied`` is refused: implied bindings are
    computed from declarations and never stored, so one in ``schema.rules``
    was placed there past validation. Bindings that do not fit the schema are
    skipped (feasibility names those). A schema with nothing to compile comes
    back as an equal copy.
    """
    compiled = schema.model_copy(deep=True)
    results: list[CompiledRule] = []
    conflicts: list[Conflict] = []
    for binding in schema.rules:
        if binding.source == "implied":
            conflicts.append(_implied_binding_conflict(schema, binding))
            continue
        rule, completed, problems = checked_binding(schema, binding)
        if rule is None or problems:
            continue
        result, found = _compile_binding(compiled, rule, completed)
        results.append(result)
        conflicts += found
    for result in results:
        conflicts += _finished_schema_conflicts(compiled, result)
    return Compilation(compiled, tuple(results), tuple(conflicts))


def _implied_binding_conflict(schema: SchemaConfig, binding: RuleBinding) -> Conflict:
    """The refusal of a binding in ``schema.rules`` that claims to be implied."""
    tables = {t.name for t in schema.tables}
    where = next((v for v in binding.roles.values() if isinstance(v, str) and v in tables),
                 "rules")
    return Conflict(
        IMPLIED_SOURCE, where, [f"rules: {binding.rule}"],
        f"the binding of {binding.rule} has source 'implied': implied bindings are "
        f"computed, not declared",
        "write source 'declared' or 'template', or leave source out; the rules a "
        "schema's declarations imply are bound without a binding")


def _finished_schema_conflicts(schema: SchemaConfig, result: CompiledRule) -> list[Conflict]:
    """What a compiled rule needs of the finished schema, after every binding compiled.

    A relationship entry's ``parent_required`` is judged here, so a
    declaration another binding added (a ``when_then`` emptying the column)
    counts whatever the order of the bindings.
    """
    out: list[Conflict] = []
    for entry in result.rule.enforce:
        if entry.kind != "relationship" or "parent_required" not in entry.spec:
            continue
        try:
            found = _parent_required_conflict(
                schema, render_enforce_spec(entry, result.rule, result.binding))
        except (RuleError, EnforcementConflict):
            continue
        if found is not None:
            out.append(Conflict(found.kind, found.where, [f"rules: {result.rule.key}"],
                                f"{result.rule.key}: {found.arithmetic}", found.remedy))
    return out


def enforce_rules(schema: SchemaConfig) -> SchemaConfig:
    """``schema`` with its bound rules compiled in, ready to generate.

    Raises:
        InfeasibleSchema: listing every bound rule that cannot be compiled,
            each named with what it lacks or contradicts.
    """
    compilation = compile_rules(schema)
    if compilation.conflicts:
        raise InfeasibleSchema(list(compilation.conflicts))
    return compilation.schema

