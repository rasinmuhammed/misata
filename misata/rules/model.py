"""The rule-pack data model.

A rule pack is a YAML file of named, versioned domain rules. Each rule names
the roles a binding must supply (tables, columns and the joins between
tables), the SQL that counts the rows breaking it, how a Misata schema makes
it hold, and two fixtures that prove the SQL: one the rule holds on and one
that breaks it a known number of times. The models below validate that shape
and the references inside it, placeholders in the SQL included; rendering and
evaluation live elsewhere.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Dict, List, Literal, Optional, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from misata.exceptions import MisataError

RoleKind = Literal["table", "column", "join"]
ColumnType = Literal["numeric", "integer", "temporal", "string", "boolean", "time", "any"]
ParamKind = Literal["string", "string_list", "number", "window"]
#: Column types whose values may be NaN or infinite.
FINITE_TYPES = ("numeric", "time")
EnforceKind = Literal["constraint", "relationship", "lifecycle", "stock_flow", "sensor_bound",
                      "window_label"]

ENFORCE_KINDS = get_args(EnforceKind)
# The patterns are shared with the published rule-pack JSON Schema, whose
# validators search for a match rather than match the whole string. ``(?!\n)``
# before ``$`` stops ``$`` matching ahead of a trailing newline in Python while
# staying valid ECMA-262, so both validators refuse ``"name\n"``.
RULE_ID_PATTERN = r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*(?!\n)$"
PACK_NAME_PATTERN = r"^[a-z][a-z0-9_]*(?!\n)$"
# Role and parameter names appear as ``{name}`` placeholders in rule SQL.
NAME_PATTERN = r"^[a-z_][a-z0-9_]*(?!\n)$"
_RULE_ID = re.compile(RULE_ID_PATTERN)
_PACK_NAME = re.compile(PACK_NAME_PATTERN)
_NAME = re.compile(NAME_PATTERN)


def _require_name(value: str, pattern: re.Pattern[str]) -> str:
    if not pattern.fullmatch(value):
        raise ValueError(f"{value!r} does not match {pattern.pattern}")
    return value


class RuleError(MisataError):
    """A rule pack, rule reference or rule binding is invalid."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RoleSpec(_Strict):
    """What a binding must supply for one role of a rule.

    A ``table`` role binds a table; a ``column`` role binds a column of the
    table bound to its ``table`` role; a ``join`` role binds the column pairs
    that link the table bound to ``from`` to the table bound to ``to``.
    ``hints`` are regular expressions over names that ``suggest`` uses to
    propose bindings. A ``finite`` numeric or time column reads NaN and
    infinite values as missing and counts each stored one as a violation of
    the rule, for rules whose arithmetic cannot take them.

    A ``time`` column holds either numbers (a cycle, a step) or instants. It
    is read as ``numeric`` when the rule's one ``window`` param is a number
    and as ``temporal`` when it is a duration such as ``24h``, so a window
    added to the time is always in the time's own units.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    kind: RoleKind
    table: Optional[str] = None
    type: ColumnType = "any"
    from_: Optional[str] = Field(None, alias="from")
    to: Optional[str] = None
    hints: List[str] = Field(default_factory=list)
    finite: bool = False
    description: Optional[str] = None

    @field_validator("hints")
    @classmethod
    def _hints_compile(cls, hints: List[str]) -> List[str]:
        for hint in hints:
            try:
                re.compile(hint)
            except re.error as exc:
                raise ValueError(f"hint {hint!r} is not a regular expression: {exc}") from exc
        return hints

    @model_validator(mode="after")
    def _fields_fit_kind(self) -> "RoleSpec":
        if self.kind == "column" and not self.table:
            raise ValueError("a column role names the table role it lives in with 'table'")
        if self.kind == "join" and not (self.from_ and self.to):
            raise ValueError("a join role names its table roles with 'from' and 'to'")
        if self.finite and not (self.kind == "column" and self.type in FINITE_TYPES):
            raise ValueError("'finite' applies to numeric and time column roles")
        if self.kind != "column" and self.table:
            raise ValueError(f"'table' applies to column roles, not {self.kind} roles")
        if self.kind != "join" and (self.from_ or self.to):
            raise ValueError(f"'from' and 'to' apply to join roles, not {self.kind} roles")
        return self


class ParamSpec(_Strict):
    """A value a binding may set, falling back to ``default``.

    ``choices``, when given, lists every value the param may take (every item,
    for a list); anything else is refused when the rule is rendered.
    """

    kind: ParamKind
    default: Optional[Any] = None
    choices: Optional[List[Any]] = None
    description: Optional[str] = None

    def refusal(self, value: Any) -> Optional[str]:
        """Why ``value`` is outside ``choices``, or ``None`` when it is allowed."""
        if self.choices is None:
            return None
        items = value if self.kind == "string_list" and isinstance(value, list) else [value]
        outside = [item for item in items if item not in self.choices]
        if not outside:
            return None
        allowed = ", ".join(str(choice) for choice in self.choices)
        return f"{', '.join(repr(item) for item in outside)} is not one of {allowed}"

    @model_validator(mode="after")
    def _default_is_a_choice(self) -> "ParamSpec":
        if self.choices is not None and not self.choices:
            raise ValueError("choices, when given, lists at least one value")
        refusal = None if self.default is None else self.refusal(self.default)
        if refusal:
            raise ValueError(f"default {refusal} of the choices")
        return self


class EnforceEntry(_Strict):
    """One declaration a bound rule compiles into before generation.

    Packs write it in the single-key form ``{constraint: {...}}``; the model
    holds it as ``kind`` and ``spec``.
    """

    kind: EnforceKind
    spec: Dict[str, Any]

    @model_validator(mode="before")
    @classmethod
    def _single_key_form(cls, data: Any) -> Any:
        if not isinstance(data, dict) or set(data) == {"kind", "spec"}:
            return data
        if len(data) != 1:
            raise ValueError(f"an enforce entry has exactly one key from {list(ENFORCE_KINDS)}, "
                             f"got {sorted(data)}")
        (kind, spec), = data.items()
        if kind not in ENFORCE_KINDS:
            raise ValueError(f"unknown enforce kind {kind!r}; "
                             f"expected one of {list(ENFORCE_KINDS)}")
        return {"kind": kind, "spec": spec}


class RuleFixture(_Strict):
    """Tables a rule is evaluated on, with the violation count it must report."""

    roles: Dict[str, Any]
    params: Dict[str, Any] = Field(default_factory=dict)
    tables: Dict[str, List[Dict[str, Any]]]
    violations: int = Field(ge=0)


class Rule(_Strict):
    """A named, versioned domain rule.

    ``violations`` is SQL returning one integer, the count of rows breaking
    the rule; ``exercised`` counts the rows it applies to and defaults to the
    subject table filtered by ``applies_when``. Placeholders in braces name
    roles, ``$params`` and ``applies_when``.
    """

    id: str
    version: int = Field(ge=1)
    title: str
    statement: str
    roles: Dict[str, RoleSpec]
    subject: Optional[str] = None
    params: Dict[str, ParamSpec] = Field(default_factory=dict)
    applies_when: Optional[str] = None
    violations: str
    exercised: Optional[str] = None
    examples: Optional[str] = None
    enforce: List[EnforceEntry] = Field(default_factory=list)
    requires_formula: List[str] = Field(default_factory=list)
    citation: Optional[str] = None
    fixtures: Dict[Literal["positive", "negative"], RuleFixture]

    @field_validator("id")
    @classmethod
    def _id_is_namespaced(cls, value: str) -> str:
        return _require_name(value, _RULE_ID)

    @field_validator("roles", "params")
    @classmethod
    def _names_are_placeholders(cls, value: Dict[str, Any]) -> Dict[str, Any]:
        bad = [name for name in value if not _NAME.fullmatch(name)]
        if bad:
            raise ValueError(f"names {bad} do not match {NAME_PATTERN}")
        return value

    @property
    def key(self) -> str:
        """``id@version``, the name a certificate records the rule under."""
        return f"{self.id}@{self.version}"

    @property
    def window_param(self) -> str | None:
        """The rule's one ``window`` param, which ``time`` roles are read by, or ``None``."""
        windows = [name for name, spec in self.params.items() if spec.kind == "window"]
        return windows[0] if len(windows) == 1 else None

    def column_type(self, role: str, params: Mapping[str, Any]) -> ColumnType:
        """The type ``role``'s column is read as when the rule is bound with ``params``.

        A ``time`` role is ``temporal`` when the window (from ``params``, else
        its default) is a duration and ``numeric`` otherwise; every other
        role is its declared type.
        """
        spec = self.roles[role]
        if spec.type != "time":
            return spec.type
        name = self.window_param
        window = params.get(name, self.params[name].default) if name is not None else None
        return "temporal" if isinstance(window, str) else "numeric"

    @property
    def subject_role(self) -> str:
        """The table role the rule is about: ``subject``, else the first table role."""
        if self.subject:
            return self.subject
        for name, spec in self.roles.items():
            if spec.kind == "table":
                return name
        raise RuleError(f"rule {self.id} declares no table role")


def _role_problems(rule: Rule) -> List[str]:
    tables = {name for name, spec in rule.roles.items() if spec.kind == "table"}
    problems = [] if tables else ["declares no table role"]
    for name, spec in rule.roles.items():
        targets = {"column": [spec.table], "join": [spec.from_, spec.to]}.get(spec.kind, [])
        problems.extend(f"role {name!r} refers to {target!r}, which is not a table role"
                        for target in targets if target not in tables)
    if rule.subject is not None and rule.subject not in tables:
        problems.append(f"subject {rule.subject!r} is not a table role")
    timed = sorted(name for name, spec in rule.roles.items() if spec.type == "time")
    if timed and rule.window_param is None:
        problems.append(f"time roles {timed} need exactly one window param to be read by")
    for name in rule.requires_formula:
        if name not in rule.roles or rule.roles[name].kind != "column":
            problems.append(f"requires_formula names {name!r}, which is not a column role")
    return problems


def _fixture_problems(rule: Rule) -> List[str]:
    problems = [f"has no {which} fixture" for which in ("positive", "negative")
                if which not in rule.fixtures]
    for which, fixture in rule.fixtures.items():
        missing = sorted(set(rule.roles) - set(fixture.roles))
        unknown = sorted(set(fixture.roles) - set(rule.roles))
        unknown_params = sorted(set(fixture.params) - set(rule.params))
        if missing:
            problems.append(f"{which} fixture does not bind roles {missing}")
        if unknown:
            problems.append(f"{which} fixture binds undeclared roles {unknown}")
        if unknown_params:
            problems.append(f"{which} fixture sets undeclared params {unknown_params}")
    negative = rule.fixtures.get("negative")
    if negative is not None and negative.violations == 0:
        problems.append("negative fixture must report at least one violation")
    return problems


# ``{role}``, ``{$param}``, ``{applies_when}`` or ``{table_role.column_role}``.
PLACEHOLDER = re.compile(r"\{(\$?[a-z_][a-z0-9_]*)(?:\.([a-z_][a-z0-9_]*))?\}")
# ``{unconverted:table_role}``: the rows of a table holding a typed value that
# does not convert, so a rule over sums can leave the groups they fall in
# unchecked rather than count them a second time.
UNCONVERTED = re.compile(r"\{unconverted:([a-z_][a-z0-9_]*)\}")
APPLIES_WHEN = "applies_when"
SQL_FIELDS = ("violations", "exercised", "examples", APPLIES_WHEN)


def _placeholder_problem(rule: Rule, field: str, name: str,
                         column: Optional[str]) -> Optional[str]:
    if column is not None:
        table_spec, column_spec = rule.roles.get(name), rule.roles.get(column)
        if (table_spec is not None and table_spec.kind == "table" and column_spec is not None
                and column_spec.kind == "column" and column_spec.table == name):
            return None
        reason = "needs a table role and a column role of that table"
    elif name.startswith("$"):
        if name[1:] in rule.params:
            return None
        reason = "names no declared param"
    elif name == APPLIES_WHEN:
        if field != APPLIES_WHEN:
            return None
        reason = "cannot appear inside applies_when itself"
    else:
        if name in rule.roles:
            return None
        reason = "names no declared role"
    text = f"{{{name}.{column}}}" if column is not None else f"{{{name}}}"
    return f"{field}: placeholder {text} {reason}"


def placeholder_problems(rule: Rule) -> List[str]:
    """Every placeholder in the rule's SQL that does not resolve, one line each.

    A placeholder names a declared role, a declared ``$param`` or
    ``applies_when`` (outside ``applies_when`` itself); the qualified form
    ``{a.b}`` names a table role ``a`` and a column role ``b`` of that table.
    A table placeholder renders as the table aliased to its role, so it cannot
    itself qualify a column (``{a}.x``).
    ``{unconverted:a}`` names a table role ``a``.
    A role cannot be called ``applies_when``, which would make the placeholder
    ambiguous.
    """
    problems = [f"role name {APPLIES_WHEN!r} is reserved" for name in rule.roles
                if name == APPLIES_WHEN]
    for field in SQL_FIELDS:
        sql = getattr(rule, field) or ""
        problems += [f"{field}: placeholder {match.group(0)} names no declared table role"
                     for match in UNCONVERTED.finditer(sql)
                     if getattr(rule.roles.get(match.group(1)), "kind", None) != "table"]
        for match in PLACEHOLDER.finditer(sql):
            problem = _placeholder_problem(rule, field, match.group(1), match.group(2))
            if problem is None and _qualifies_table(rule, match, sql):
                problem = (f"{field}: placeholder {match.group(0)} declares a table under its "
                           f"role name; refer to its columns as {{{match.group(1)}.<column role>}}")
            if problem is not None:
                problems.append(problem)
    return problems


def _qualifies_table(rule: Rule, match: re.Match[str], sql: str) -> bool:
    """Whether a bare table placeholder is used as a qualifier, as in ``{t}.col``."""
    spec = rule.roles.get(match.group(1))
    return (match.group(2) is None and spec is not None and spec.kind == "table"
            and sql.startswith(".", match.end()))


def reference_problems(rule: Rule) -> List[str]:
    """Every role or placeholder reference that does not resolve: what rendering relies on."""
    return _role_problems(rule) + placeholder_problems(rule)


def rule_problems(rule: Rule) -> List[str]:
    """Every reference inside ``rule`` that does not resolve, fixtures included, one line each."""
    return reference_problems(rule) + _fixture_problems(rule)


class RulePack(_Strict):
    """A file of rules sharing one namespace: every rule id is ``<pack>.<name>``."""

    pack: str
    description: str
    rules: List[Rule]

    @field_validator("pack")
    @classmethod
    def _pack_is_a_name(cls, value: str) -> str:
        return _require_name(value, _PACK_NAME)

    @model_validator(mode="after")
    def _rules_are_consistent(self) -> "RulePack":
        problems: List[str] = []
        seen: set = set()
        for rule in self.rules:
            if not rule.id.startswith(f"{self.pack}."):
                problems.append(f"rule {rule.id}: id is outside pack {self.pack!r}")
            if rule.id in seen:
                problems.append(f"rule {rule.id}: id is declared more than once")
            seen.add(rule.id)
            problems.extend(f"rule {rule.id}: {problem}" for problem in rule_problems(rule))
        if problems:
            raise ValueError("; ".join(problems))
        return self
