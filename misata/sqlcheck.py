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
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

if TYPE_CHECKING:
    from misata.schema import Column

#: A numeric literal.
_NUM = r"(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)"
#: A column name, bare or double-quoted.
_IDENT = r"\"?([A-Za-z_][\w$]*)\"?"

_CAST = re.compile(
    r"::\s*(?:character\s+varying|bit\s+varying|double\s+precision"
    r"|(?:timestamp|time)\s+with(?:out)?\s+time\s+zone|\"?[A-Za-z_]\w*\"?)"
    r"(?:\s*\(\s*\d+(?:\s*,\s*\d+)?\s*\))?(?:\[\])?",
    re.I)
_CAST_CALL = re.compile(r"\bCAST\s*\(\s*('[^']*'|[^()]+?)\s+AS\s+[\w\s]+?(?:\(\s*\d+(?:\s*,\s*\d+)?\s*\))?\s*\)",
                        re.I)
_WRAPPED_ATOM = re.compile(r"(?<![\w\"])\(\s*(\"?[A-Za-z_][\w$]*\"?|'(?:[^']|'')*'|-?\d+(?:\.\d+)?)\s*\)")
_ARRAY = r"\s*\((?:\s*\(\s*ARRAY\s*\[([^\]]*)\]\s*\)|\s*ARRAY\s*\[([^\]]*)\])\s*\)"
_ANY_ARRAY = re.compile(r"=\s*ANY" + _ARRAY, re.I)
_NOT_ALL_ARRAY = re.compile(r"<>\s*ALL" + _ARRAY, re.I)

_IN = re.compile(r"^" + _IDENT + r"\s+IN\s*\((.*)\)$", re.I | re.S)
_BETWEEN = re.compile(r"^" + _IDENT + r"\s+BETWEEN\s+" + _NUM + r"\s+AND\s+" + _NUM + r"$", re.I)
_BOUND = re.compile(r"^" + _IDENT + r"\s*(>=|>|<=|<)\s*" + _NUM + r"$")
_BOUND_FLIPPED = re.compile(r"^" + _NUM + r"\s*(>=|>|<=|<)\s*" + _IDENT + r"$")
_EQUALS = re.compile(r"^" + _IDENT + r"\s*=\s*('(?:[^']|'')*'|" + _NUM + r")$")
_LENGTH = re.compile(r"^(?:char_|character_)?length\s*\(\s*" + _IDENT + r"\s*\)\s*(<=|<)\s*(\d+)$",
                     re.I)
_PAIR = re.compile(r"^" + _IDENT + r"\s*(>=|>|<=|<)\s*" + _IDENT + r"$")
_NOT_NULL = re.compile(r"^" + _IDENT + r"\s+IS\s+NOT\s+NULL$", re.I)
_IS_NULL = re.compile(r"^" + _IDENT + r"\s+IS\s+NULL$", re.I)
_KEYWORDS = frozenset({"NULL", "TRUE", "FALSE"})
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

    @property
    def complete(self) -> bool:
        return not self.unread

    @property
    def reason(self) -> Optional[str]:
        if not self.unread:
            return None
        return "cannot translate " + "; ".join(f"`{part}`" for part in self.unread)

    def _put(self, column: str, key: str, value: Any) -> None:
        self.columns.setdefault(column, {})[key] = value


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


def normalise(expression: str) -> str:
    """One spelling for a CHECK expression, whichever database rendered it."""
    text = expression.strip()
    if re.match(r"^CHECK\b", text, re.I):
        text = text[5:].strip()
    previous = None
    while previous != text:
        previous = text
        text = _CAST.sub("", text)
        text = _CAST_CALL.sub(r"\1", text)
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
        if (m and len(_split_top(rule, "OR")) == 1
                and re.search(rf"\b{re.escape(m.group(1))}\b", rule)):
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
    m = _IN.match(part)
    if m and not re.search(r"\bNOT\s+IN\b", part, re.I):
        out._put(m.group(1), "choices", list_literals(m.group(2)))
        return True
    m = _BETWEEN.match(part)
    if m:
        out._put(m.group(1), "min", float(m.group(2)))
        out._put(m.group(1), "max", float(m.group(3)))
        return True
    m = _LENGTH.match(part)
    if m:
        out._put(m.group(1), "max_length", int(m.group(3)) - (1 if m.group(2) == "<" else 0))
        return True
    m = _BOUND.match(part) or _BOUND_FLIPPED.match(part)
    if m:
        if m.re is _BOUND:
            column, op, value = m.group(1), m.group(2), float(m.group(3))
        else:
            column, op, value = m.group(3), _FLIP[m.group(2)], float(m.group(1))
        side = "min" if op in (">=", ">") else "max"
        out._put(column, side, value)
        out._put(column, "_strict_" + side, op in (">", "<"))
        return True
    m = _EQUALS.match(part)
    if m:
        out._put(m.group(1), "choices", [_literal(m.group(2))])
        return True
    m = _NOT_NULL.match(part)
    if m:
        out.not_null.append(m.group(1))
        return True
    m = _PAIR.match(part)
    if m and m.group(1).upper() not in _KEYWORDS and m.group(3).upper() not in _KEYWORDS:
        out.pairs.append((m.group(1), m.group(2), m.group(3)))
        return True
    return False


def translate_check(expression: str) -> CheckTranslation:
    """Read a CHECK expression as declarations generation can honour.

    Handles ``col IN (...)`` (and Postgres's ``= ANY (ARRAY[...])``),
    ``col = literal``, ``col BETWEEN x AND y``, numeric bounds on either side,
    ``length(col) <= n``, ``col IS NOT NULL`` and orderings between two
    columns, joined by AND, optionally under a ``col IS NULL OR`` guard.
    Everything else is listed in :attr:`CheckTranslation.unread`.
    """
    out = CheckTranslation()
    text = _without_null_guard(normalise(expression))
    if len(_split_top(text, "OR")) > 1:
        out.unread.append(text)
        return out
    for part in _split_top(text, "AND"):
        if not _read_conjunct(part, out):
            out.unread.append(part)
    return out


def apply_rules(col: "Column", rule: Dict[str, Any]) -> "Column":
    """``col`` with the rules :func:`translate_check` read for it folded in.

    A choice list makes the column categorical; bounds become ``min`` and
    ``max`` (a strict bound steps one unit, or 0.01, inward); a length limit
    tightens ``max_length``. Bounds on a column whose distribution the engine
    chose make the draw uniform between them.
    """
    from misata.schema import Column as _Column

    params = dict(col.distribution_params or {})
    col_type = col.type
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
    if col_type in ("int", "float"):
        step = 1 if col_type == "int" else 0.01
        for side in ("min", "max"):
            if side in rule:
                v = rule[side]
                if rule.get("_strict_" + side):
                    v = v + step if side == "min" else v - step
                params[side] = int(v) if col_type == "int" else v
        if ("min" in rule or "max" in rule) and params.get("_distribution_is_default"):
            params = {k: v for k, v in params.items()
                      if k not in ("distribution", "_distribution_is_default")}
            params["distribution"] = "uniform" if "min" in params and "max" in params else "normal"
            if params["distribution"] == "normal":
                params.pop("_distribution_is_default", None)
    folded: "Column" = _Column(name=col.name, type=col_type, nullable=col.nullable,
                               unique=col.unique, distribution_params=params)
    return folded
