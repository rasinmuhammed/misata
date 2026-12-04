"""SQL CHECK expressions read as column declarations.

One translator serves every source of a CHECK: DDL handed to
:func:`misata.from_ddl`, SQLite's stored ``CREATE TABLE`` text, Postgres's
``pg_get_constraintdef`` and DuckDB's ``duckdb_constraints()``. Each renders
the same rule differently (Postgres adds casts and ``= ANY (ARRAY[...])``,
DuckDB adds parentheses), so an expression is first normalised to one
spelling and then read conjunct by conjunct.

A conjunct the translator understands becomes a declaration generation
honours: a choice list, a bound, a length limit, a NOT NULL, or an ordering
between two columns. Anything else is returned as untranslated with the
reason, never guessed at.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
import math
from typing import TYPE_CHECKING, Any, Collection, Dict, List, Optional, Tuple

if TYPE_CHECKING:
    from misata.schema import Column

#: A numeric literal.
_NUM = r"(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)"
#: A column name, bare or double-quoted (a quoted name may hold any character).
_IDENT = r"(\"(?:[^\"]|\"\")+\"|[A-Za-z_][\w$]*)"

_CAST = re.compile(
    r"::\s*(?:character\s+varying|bit\s+varying|double\s+precision"
    r"|(?:timestamp|time)\s+with(?:out)?\s+time\s+zone|\"?[A-Za-z_]\w*\"?)"
    r"(?:\s*\(\s*\d+(?:\s*,\s*\d+)?\s*\))?(?:\[\])?",
    re.I)
_CAST_CALL = re.compile(r"\bCAST\s*\(\s*('[^']*'|[^()]+?)\s+AS\s+[\w\s]+?(?:\(\s*\d+(?:\s*,\s*\d+)?\s*\))?\s*\)",
                        re.I)
_WRAPPED_ATOM = re.compile(r"(?<![\w\"])\(\s*(\"(?:[^\"]|\"\")+\"|[A-Za-z_][\w$]*|'(?:[^']|'')*'"
                           r"|-?\d+(?:\.\d+)?)\s*\)")
_ARRAY = r"\s*\((?:\s*\(\s*ARRAY\s*\[([^\]]*)\]\s*\)|\s*ARRAY\s*\[([^\]]*)\])\s*\)"
_ANY_ARRAY = re.compile(r"=\s*ANY" + _ARRAY, re.I)
_NOT_ALL_ARRAY = re.compile(r"<>\s*ALL" + _ARRAY, re.I)

_IN_HEAD = re.compile(r"^" + _IDENT + r"\s+IN\s*(?=\()", re.I)
_BETWEEN = re.compile(r"^" + _IDENT + r"\s+BETWEEN\s+" + _NUM + r"\s+AND\s+" + _NUM + r"$", re.I)
_BOUND = re.compile(r"^" + _IDENT + r"\s*(>=|>|<=|<)\s*" + _NUM + r"$")
_BOUND_FLIPPED = re.compile(r"^" + _NUM + r"\s*(>=|>|<=|<)\s*" + _IDENT + r"$")
_EQUALS = re.compile(r"^" + _IDENT + r"\s*=\s*('(?:[^']|'')*'|" + _NUM + r"|TRUE|FALSE)$", re.I)
_LENGTH = re.compile(r"^(?:char_|character_)?length\s*\(\s*" + _IDENT + r"\s*\)\s*(<=|<)\s*(\d+)$",
                     re.I)
_PAIR = re.compile(r"^" + _IDENT + r"\s*(>=|>|<=|<)\s*" + _IDENT + r"$")
_NOT_NULL = re.compile(r"^" + _IDENT + r"\s+IS\s+NOT\s+NULL$", re.I)
_IS_NULL = re.compile(r"^" + _IDENT + r"\s+IS\s+NULL$", re.I)
#: ``'-5'::integer``: a quoted number Postgres casts to a number type.
_QUOTED_NUMBER = re.compile(
    r"'(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)'\s*::\s*(?:integer|int[248]?|bigint|smallint|numeric"
    r"|decimal|real|double\s+precision|float[48]?)(?:\s*\(\s*\d+(?:\s*,\s*\d+)?\s*\))?",
    re.I)
#: ``x >= '-5'``: a quoted number in a range comparison, as DuckDB's
#: ``CAST('-5' AS INTEGER)`` reads once the cast is removed. The database casts it to the column's type, so it is a number.
_RANGE_QUOTED_NUMBER = re.compile(
    r"(>=|<=|>|<)\s*'" + _NUM + r"'|'" + _NUM + r"'(\s*)(?=>=|<=|>|<)")
_FLIP = {">": "<", ">=": "<=", "<": ">", "<=": ">="}


@dataclass(frozen=True)
class Untranslated:
    """A constraint the database declares that generation does not honour.

    The database still enforces it, so rows may violate it; seeding refuses
    the table unless the caller accepts that.
    """

    table: str
    expression: str
    reason: str
    kind: str = "CHECK"

    def __str__(self) -> str:
        return f"{self.table}: {self.kind} ({self.expression}): {self.reason}"


@dataclass
class SchemaReport:
    """What a schema read from DDL or a database could not translate."""

    untranslated: List[Untranslated] = field(default_factory=list)

    def tables(self) -> List[str]:
        """Tables with at least one untranslated constraint, in report order."""
        return list(dict.fromkeys(item.table for item in self.untranslated))

    def summary(self) -> str:
        if not self.untranslated:
            return "Every constraint was translated."
        lines = [f"{len(self.untranslated)} constraint(s) not translated:"]
        lines += [f"  - {item}" for item in self.untranslated]
        return "\n".join(lines)


@dataclass
class CheckTranslation:
    """A CHECK expression read as declarations.

    Attributes:
        columns: Per-column rules: ``choices``, ``min``/``max`` (with
            ``_strict_min``/``_strict_max`` for ``>``/``<``) and ``max_length``.
        pairs: ``(a, op, b)`` orderings between two columns.
        not_null: Columns the expression requires to be present.
        unread: Conjuncts the translator could not read.
    """

    columns: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    pairs: List[Tuple[str, str, str]] = field(default_factory=list)
    not_null: List[str] = field(default_factory=list)
    unread: List[str] = field(default_factory=list)
    empty: List[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return not (self.unread or self.empty)

    @property
    def reason(self) -> Optional[str]:
        parts = list(self.empty)
        if self.unread:
            parts.append("cannot translate " + "; ".join(f"`{part}`" for part in self.unread))
        return "; ".join(parts) or None

    def _put(self, column: str, key: str, value: Any) -> None:
        rule = {key: value}
        if key in ("min", "max"):
            rule["_strict_" + key] = False
        self.add(column, rule)

    def add(self, column: str, rule: Dict[str, Any]) -> None:
        """Combine ``rule`` with what is already known about ``column``.

        Raises:
            EmptyRule: the rules together admit no value.
        """
        self.columns[column] = merge_rules(self.columns.get(column, {}), rule, column)


class EmptyRule(ValueError):
    """Rules on one column that no value satisfies together."""


def _tighter(a: Tuple[float, bool], b: Tuple[float, bool], side: str) -> Tuple[float, bool]:
    """The stricter of two ``(bound, strict)`` limits on the same side."""
    if a[0] == b[0]:
        return a[0], a[1] or b[1]
    larger = a if a[0] > b[0] else b
    smaller = b if larger is a else a
    return larger if side == "min" else smaller


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def merge_rules(a: Dict[str, Any], b: Dict[str, Any], column: str = "the column") -> Dict[str, Any]:
    """Every rule of ``a`` and of ``b`` holding at once, on one column.

    The larger of two minimums and the smaller of two maximums win, the
    stricter of two equal bounds; choice lists intersect; length limits take
    the shorter. A choice outside the bounds is dropped. This is the one place
    rules combine, for DDL, catalogs and dbt alike.

    Raises:
        EmptyRule: no value satisfies both.
    """
    out = {k: v for k, v in a.items()}
    for side in ("min", "max"):
        if side in b:
            new = (b[side], bool(b.get("_strict_" + side)))
            old = (a[side], bool(a.get("_strict_" + side))) if side in a else new
            out[side], out["_strict_" + side] = _tighter(old, new, side)
    if "max_length" in b:
        out["max_length"] = min(b["max_length"], a.get("max_length", b["max_length"]))
    if "choices" in b:
        if "choices" in a:
            allowed = {str(v) for v in b["choices"]}
            out["choices"] = [v for v in a["choices"] if str(v) in allowed]
        else:
            out["choices"] = list(b["choices"])
    for key, value in b.items():
        out.setdefault(key, value)
    _check_not_empty(out, column)
    return out


def _within(value: float, rule: Dict[str, Any]) -> bool:
    if "min" in rule and (value < rule["min"] or (rule.get("_strict_min") and value == rule["min"])):
        return False
    if "max" in rule and (value > rule["max"] or (rule.get("_strict_max") and value == rule["max"])):
        return False
    return True


def _check_not_empty(rule: Dict[str, Any], column: str) -> None:
    if "choices" in rule:
        kept = [v for v in rule["choices"]
                if (n := _number(v)) is None or _within(n, rule)]
        if "max_length" in rule:
            kept = [v for v in kept if len(str(v)) <= rule["max_length"]]
        rule["choices"] = kept
        if not kept:
            raise EmptyRule(f"the rules on {column} admit no value")
    lo, hi = rule.get("min"), rule.get("max")
    if lo is not None and hi is not None and (
            lo > hi or (lo == hi and (rule.get("_strict_min") or rule.get("_strict_max")))):
        raise EmptyRule(f"the rules on {column} admit no value (min {lo}, max {hi})")


def _ident(token: str) -> str:
    """A column name as matched, without its double quotes."""
    if len(token) > 1 and token[0] == '"' and token[-1] == '"':
        return token[1:-1].replace('""', '"')
    return token


def balanced(text: str, start: int) -> Optional[str]:
    """The contents of the parenthesis opening at ``text[start]``, quotes respected."""
    depth = 0
    quoted = False
    for i in range(start, len(text)):
        ch = text[i]
        if ch == "'":
            quoted = not quoted
        elif quoted:
            continue
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return text[start + 1:i]
    return None


def check_bodies(text: str) -> List[str]:
    """The expression of every ``CHECK (...)`` in ``text``."""
    out = []
    for m in re.finditer(r"\bCHECK\s*\(", text, re.I):
        body = balanced(text, m.end() - 1)
        if body:
            out.append(body)
    return out


def _unwrap(text: str) -> str:
    """``text`` without parentheses that enclose all of it."""
    text = text.strip()
    while text.startswith("(") and balanced(text, 0) == text[1:-1]:
        text = text[1:-1].strip()
    return text


def _unwrap_atom(m: "re.Match[str]") -> str:
    """A parenthesised name or literal without its parentheses, unless it is an IN list."""
    if re.search(r"\bIN\s*$", m.string[:m.start()], re.I):
        return m.group(0)
    return m.group(1)


def _unquote_number(m: "re.Match[str]") -> str:
    return f"{m.group(1)} {m.group(2)}" if m.group(1) else m.group(3) + m.group(4)


def normalise(expression: str) -> str:
    """One spelling for a CHECK expression, whichever database rendered it."""
    text = expression.strip()
    if re.match(r"^CHECK\b", text, re.I):
        text = text[5:].strip()
    text = _QUOTED_NUMBER.sub(r"\1", text)
    previous = None
    while previous != text:
        previous = text
        text = _CAST.sub("", text)
        text = _CAST_CALL.sub(r"\1", text)
        text = _RANGE_QUOTED_NUMBER.sub(_unquote_number, text)
        text = _WRAPPED_ATOM.sub(_unwrap_atom, text)
        text = _ANY_ARRAY.sub(lambda m: f" IN ({m.group(1) or m.group(2)})", text)
        text = _NOT_ALL_ARRAY.sub(lambda m: f" NOT IN ({m.group(1) or m.group(2)})", text)
    text = re.sub(r"\s+", " ", text)
    return _unwrap(text)


def _split_top(text: str, keyword: str) -> List[str]:
    """``text`` split on ``keyword`` (AND or OR) outside parentheses and quotes.

    The AND of ``x BETWEEN a AND b`` belongs to the BETWEEN and does not split.
    """
    parts: List[str] = []
    depth, start, i, quoted, between = 0, 0, 0, False, False
    pattern = re.compile(r"\b(" + keyword + r"|BETWEEN)\b", re.I)
    while i < len(text):
        ch = text[i]
        if ch == "'":
            quoted = not quoted
        elif not quoted and ch == "(":
            depth += 1
        elif not quoted and ch == ")":
            depth -= 1
        elif not quoted and depth == 0:
            m = pattern.match(text, i)
            if m and (i == 0 or not (text[i - 1].isalnum() or text[i - 1] == "_")):
                word = m.group(1).upper()
                if word == "BETWEEN":
                    between = True
                elif between and word == "AND":
                    between = False
                else:
                    parts.append(text[start:i])
                    start = m.end()
                i = m.end()
                continue
        i += 1
    parts.append(text[start:])
    return [_unwrap(p) for p in parts if p.strip()]


def _without_null_guard(text: str) -> str:
    """The rule inside ``col IS NULL OR <rule>``, which holds wherever col has a value.

    That guard is how SQL writes a rule on an optional column, and generation
    leaves nulls alone, so the rule is what remains. Any other OR is
    returned unchanged.
    """
    parts = _split_top(text, "OR")
    if len(parts) != 2:
        return text
    for guard, rule in (parts, parts[::-1]):
        m = _IS_NULL.match(guard)
        if m and len(_split_top(rule, "OR")) == 1 and _ident(m.group(1)) in rule:
            return rule
    return text


def _literal(token: str) -> Any:
    token = token.strip()
    if token.startswith("'") and token.endswith("'"):
        return token[1:-1].replace("''", "'")
    return token.strip("\"")


def list_literals(body: str) -> List[Any]:
    """The comma-separated literals of an IN list, unquoted."""
    items: List[str] = []
    current: List[str] = []
    quoted = False
    for ch in body:
        if ch == "'":
            quoted = not quoted
        if ch == "," and not quoted:
            items.append("".join(current))
            current = []
        else:
            current.append(ch)
    items.append("".join(current))
    return [_literal(item) for item in items if item.strip()]


def _read_conjunct(part: str, out: CheckTranslation) -> bool:
    """Fold one conjunct into ``out``; False when it is not a shape generation honours."""
    choices = _in_list(part)
    if choices is not None:
        out._put(choices[0], "choices", choices[1])
        return True
    m = _BETWEEN.match(part)
    if m:
        out._put(_ident(m.group(1)), "min", float(m.group(2)))
        out._put(_ident(m.group(1)), "max", float(m.group(3)))
        return True
    m = _LENGTH.match(part)
    if m:
        out._put(_ident(m.group(1)), "max_length",
                 int(m.group(3)) - (1 if m.group(2) == "<" else 0))
        return True
    m = _BOUND.match(part) or _BOUND_FLIPPED.match(part)
    if m:
        if m.re is _BOUND:
            column, op, value = _ident(m.group(1)), m.group(2), float(m.group(3))
        else:
            column, op, value = _ident(m.group(3)), _FLIP[m.group(2)], float(m.group(1))
        side = "min" if op in (">=", ">") else "max"
        out.add(column, {side: value, "_strict_" + side: op in (">", "<")})
        return True
    m = _EQUALS.match(part)
    if m:
        token = m.group(2)
        literal = token.upper() == "TRUE" if token.upper() in ("TRUE", "FALSE") else _literal(token)
        out._put(_ident(m.group(1)), "choices", [literal])
        return True
    m = _NOT_NULL.match(part)
    if m:
        out.not_null.append(_ident(m.group(1)))
        return True
    m = _PAIR.match(part)
    if m:
        out.pairs.append((_ident(m.group(1)), m.group(2), _ident(m.group(3))))
        return True
    return False


def _in_list(part: str) -> Optional[Tuple[str, List[Any]]]:
    """``(column, values)`` for ``col IN (...)`` filling the whole conjunct, else None."""
    m = _IN_HEAD.match(part)
    if not m:
        return None
    body = balanced(part, m.end())
    if body is None or part[m.end():].strip() != f"({body})":
        return None
    return _ident(m.group(1)), list_literals(body)


def _one_of(text: str) -> Optional[Tuple[str, List[Any]]]:
    """An OR of ``col IN (...)`` and ``col = literal`` on one column, as one choice list."""
    column, values = None, []
    for part in _split_top(text, "OR"):
        probe = CheckTranslation()
        if not _read_conjunct(part, probe) or len(probe.columns) != 1 or probe.pairs:
            return None
        (name, rule), = probe.columns.items()
        if set(rule) != {"choices"} or (column is not None and name.lower() != column.lower()):
            return None
        column = name
        values += [v for v in rule["choices"] if v not in values]
    return (column, values) if column else None


def translate_check(expression: str,
                    columns: Optional[Collection[str]] = None) -> CheckTranslation:
    """Read a CHECK expression as declarations generation can honour.

    Handles ``col IN (...)`` (and Postgres's ``= ANY (ARRAY[...])``),
    ``col = literal``, ``col BETWEEN x AND y``, numeric bounds on either side,
    ``length(col) <= n``, ``col IS NOT NULL`` and orderings between two
    columns, joined by AND, optionally under a ``col IS NULL OR`` guard; an
    OR of ``IN`` and ``=`` on one column reads as one choice list. Rules on
    one column combine by :func:`merge_rules`. Given the table's ``columns``,
    each name resolves to one of them (an unquoted name ignores case), and a
    rule or a comparison naming anything else (``CURRENT_DATE``, another
    table's column) is unread. Everything else is listed in
    :attr:`CheckTranslation.unread`; rules no value satisfies together are
    listed in :attr:`CheckTranslation.empty`.
    """
    out = CheckTranslation()
    text = _without_null_guard(normalise(expression))
    try:
        for part in _split_top(text, "AND"):
            if len(_split_top(part, "OR")) > 1:
                merged = _one_of(part)
                if merged is None:
                    out.unread.append(part)
                else:
                    out.add(merged[0], {"choices": merged[1]})
            elif not _read_conjunct(part, out):
                out.unread.append(part)
    except EmptyRule as exc:
        out.empty.append(str(exc))
    if columns is not None:
        _resolve(out, columns)
    return out


def resolve_name(name: str, columns: Collection[str]) -> Optional[str]:
    """The column ``name`` refers to: exact, else the one equal ignoring case."""
    if name in columns:
        return name
    folded = [c for c in columns if c.lower() == name.lower()]
    return folded[0] if len(folded) == 1 else None


def _resolve(out: "CheckTranslation", columns: Collection[str]) -> None:
    """Rename every reference to the table's own column; report what names none."""
    resolved: Dict[str, Dict[str, Any]] = {}
    for name, rule in out.columns.items():
        target = resolve_name(name, columns)
        if target is None:
            out.unread.append(f"a rule on {name}, which is not a column of the table")
            continue
        try:
            resolved[target] = merge_rules(resolved.get(target, {}), rule, target)
        except EmptyRule as exc:
            out.empty.append(str(exc))
    out.columns = resolved
    pairs = []
    for a, op, b in out.pairs:
        ra, rb = resolve_name(a, columns), resolve_name(b, columns)
        if ra is None or rb is None:
            out.unread.append(f"{a} {op} {b}")
        else:
            pairs.append((ra, op, rb))
    out.pairs = pairs
    kept = []
    for name in out.not_null:
        target = resolve_name(name, columns)
        if target is None:
            out.unread.append(f"{name} IS NOT NULL")
        else:
            kept.append(target)
    out.not_null = kept


def _bound(value: float, side: str, strict: bool, col_type: str,
           decimals: Optional[int]) -> float:
    """The extreme value a column may hold under one bound.

    An integer takes the first whole number inside the bound (the ceiling of
    a minimum, the floor of a maximum, one further in when strict). A float
    steps one unit of its last decimal inside a strict bound, or to the next
    representable number when it has no fixed decimals.
    """
    if col_type == "int":
        if side == "min":
            whole = math.ceil(value)
            return whole + 1 if strict and whole == value else whole
        whole = math.floor(value)
        return whole - 1 if strict and whole == value else whole
    if not strict:
        return value
    if decimals is not None:
        unit = 10.0 ** -decimals
        scaled = value / unit
        steps = math.floor(scaled) + 1 if side == "min" else math.ceil(scaled) - 1
        return round(steps * unit, decimals)
    return math.nextafter(value, math.inf if side == "min" else -math.inf)


def apply_rules(col: "Column", rule: Dict[str, Any]) -> "Column":
    """``col`` with the rules :func:`translate_check` read for it folded in.

    A choice list makes the column categorical (a boolean keeps its type and
    holds the one value allowed); bounds become ``min`` and ``max``, the
    first value inside each (see :func:`_bound`), and are refused on a
    column that is not numeric; a length limit tightens ``max_length``. Bounds on a column whose distribution the engine chose
    make the draw uniform between them.

    Raises:
        EmptyRule: the bounds leave no value of the column's type, or the
            column's type takes no numeric bound.
    """
    from misata.schema import Column as _Column

    params = dict(col.distribution_params or {})
    col_type = col.type
    if "choices" in rule and col_type == "boolean":
        values = {str(v).lower() for v in rule["choices"]}
        if values <= {"true", "false"} and len(values) == 1:
            params["probability"] = 1.0 if values == {"true"} else 0.0
            rule = {k: v for k, v in rule.items() if k != "choices"}
    if "choices" in rule:
        choices = rule["choices"]
        if col_type in ("int", "float"):
            try:
                choices = [int(c) if col_type == "int" else float(c) for c in choices]
            except ValueError:
                pass
        col_type = "categorical"
        params = {k: v for k, v in params.items() if k not in ("distribution", "min", "max")}
        params["choices"] = choices
    if "max_length" in rule:
        params["max_length"] = min(rule["max_length"], params.get("max_length", 10**9))
    if ("min" in rule or "max" in rule) and col_type not in ("int", "float"):
        raise EmptyRule(f"a numeric bound on {col.name}, a {col_type} column, "
                        f"admits no value Misata can generate")
    if col_type in ("int", "float"):
        decimals = params.get("decimals")
        for side in ("min", "max"):
            if side in rule:
                v = _bound(float(rule[side]), side, bool(rule.get("_strict_" + side)), col_type,
                           decimals if isinstance(decimals, int) else None)
                params[side] = int(v) if col_type == "int" else v
        lo, hi = params.get("min"), params.get("max")
        if ("min" in rule or "max" in rule) and lo is not None and hi is not None and lo > hi:
            raise EmptyRule(f"the rules on {col.name} admit no {col_type} value "
                            f"(min {lo}, max {hi})")
        if ("min" in rule or "max" in rule) and params.get("_distribution_is_default"):
            params = {k: v for k, v in params.items()
                      if k not in ("distribution", "_distribution_is_default")}
            params["distribution"] = "uniform" if "min" in params and "max" in params else "normal"
            if params["distribution"] == "normal":
                params.pop("_distribution_is_default", None)
    folded: "Column" = _Column(name=col.name, type=col_type, nullable=col.nullable,
                               unique=col.unique, description=col.description,
                               distribution_params=params)
    return folded
