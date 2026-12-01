"""SQL expressions of generated columns, read as Misata formulas.

A column declared ``GENERATED ALWAYS AS (expr)`` holds what ``expr``
computes. :func:`to_formula` turns the common shapes of ``expr`` into a
formula the formula engine (:mod:`misata.formulas`) evaluates on each batch,
so files carry the value the database would compute:

* arithmetic ``+ - * %``, and ``/`` where an operand is a float;
* ``||`` concatenation;
* comparisons, ``AND``, ``OR``, ``NOT``, ``IS [NOT] NULL``;
* ``CASE WHEN ... THEN ... [ELSE ...] END``;
* ``COALESCE``, ``ABS``, ``ROUND``, ``UPPER``, ``LOWER``, ``LENGTH``, and a
  ``CAST`` to a non-integer type.

Anything else returns no formula and the reason, never an approximation.
Integer division is refused because SQLite and Postgres truncate it and
DuckDB does not.
"""

from __future__ import annotations

import keyword
import re
from typing import Dict, List, Mapping, Optional, Tuple

from misata.sqlcheck import normalise

_TOKEN = re.compile(r"""
    \s*(?:
      (?P<num>\d+\.\d*|\.\d+|\d+(?:[eE][-+]?\d+)?)
    | (?P<str>'(?:[^']|'')*')
    | (?P<qid>"(?:[^"]|"")+")
    | (?P<word>[A-Za-z_][\w$]*)
    | (?P<op>\|\||<>|!=|<=|>=|[-+*/%()=<>,])
    )""", re.X)

#: SQL functions and the formula function each becomes, with its arity.
_FUNCTIONS = {"COALESCE": ("coalesce", None), "ABS": ("abs", 1), "ROUND": ("round", None),
              "UPPER": ("upper", 1), "LOWER": ("lower", 1), "LENGTH": ("length", 1),
              "CHAR_LENGTH": ("length", 1)}
_INTEGER_TYPES = {"INT", "INTEGER", "BIGINT", "SMALLINT", "TINYINT", "HUGEINT", "INT2",
                  "INT4", "INT8"}
_COMPARE = {"=": "==", "<>": "!=", "!=": "!=", "<": "<", "<=": "<=", ">": ">", ">=": ">="}


class _Untranslatable(ValueError):
    """The expression has a part with no formula equivalent."""


class _Parser:
    """Recursive descent over one expression, building formula text and a type per node.

    A node's type is ``int``, ``float``, ``text``, ``bool`` or ``None`` when
    unknown; it decides whether ``/`` is an integer division.
    """

    def __init__(self, text: str, columns: Mapping[str, Optional[str]]) -> None:
        self.tokens = self._tokenise(text)
        self.pos = 0
        self.columns = columns

    @staticmethod
    def _tokenise(text: str) -> List[Tuple[str, str]]:
        tokens, pos = [], 0
        while pos < len(text):
            m = _TOKEN.match(text, pos)
            if not m or m.end() == pos:
                if text[pos:].strip():
                    raise _Untranslatable(f"cannot translate `{text[pos:].strip()}`")
                break
            kind = m.lastgroup or ""
            tokens.append((kind, m.group(kind)))
            pos = m.end()
        return tokens

    # -- token helpers -------------------------------------------------------

    def _peek(self, offset: int = 0) -> Tuple[str, str]:
        i = self.pos + offset
        return self.tokens[i] if i < len(self.tokens) else ("end", "")

    def _word(self, *words: str) -> bool:
        kind, value = self._peek()
        if kind == "word" and value.upper() in words:
            self.pos += 1
            return True
        return False

    def _op(self, *ops: str) -> Optional[str]:
        kind, value = self._peek()
        if kind == "op" and value in ops:
            self.pos += 1
            return value
        return None

    def _expect_op(self, op: str) -> None:
        if not self._op(op):
            raise _Untranslatable(f"expected `{op}`")

    # -- grammar -------------------------------------------------------------

    def parse(self) -> str:
        text, _ = self._or()
        if self.pos != len(self.tokens):
            raise _Untranslatable(f"cannot translate `{self._peek()[1]}` here")
        return text

    def _or(self) -> Tuple[str, Optional[str]]:
        text, kind = self._and()
        while self._word("OR"):
            right, _ = self._and()
            text, kind = f"({text} | {right})", "bool"
        return text, kind

    def _and(self) -> Tuple[str, Optional[str]]:
        text, kind = self._not()
        while self._word("AND"):
            right, _ = self._not()
            text, kind = f"({text} & {right})", "bool"
        return text, kind

    def _not(self) -> Tuple[str, Optional[str]]:
        if self._word("NOT"):
            inner, _ = self._not()
            return f"where({inner}, False, True)", "bool"
        return self._compare()

    def _compare(self) -> Tuple[str, Optional[str]]:
        text, kind = self._concat()
        if self._word("IS"):
            negated = self._word("NOT")
            if not self._word("NULL"):
                raise _Untranslatable("only IS NULL and IS NOT NULL are read")
            return f"{'notnull' if negated else 'isnull'}({text})", "bool"
        op = self._op(*_COMPARE)
        if op:
            right, _ = self._concat()
            return f"({text} {_COMPARE[op]} {right})", "bool"
        return text, kind

    def _concat(self) -> Tuple[str, Optional[str]]:
        text, kind = self._add()
        parts = [text]
        while self._op("||"):
            parts.append(self._add()[0])
        if len(parts) > 1:
            return f"concat({', '.join(parts)})", "text"
        return text, kind

    def _add(self) -> Tuple[str, Optional[str]]:
        text, kind = self._mul()
        while True:
            op = self._op("+", "-")
            if not op:
                return text, kind
            right, right_kind = self._mul()
            text, kind = f"({text} {op} {right})", _numeric(kind, right_kind)

    def _mul(self) -> Tuple[str, Optional[str]]:
        text, kind = self._unary()
        while True:
            op = self._op("*", "/", "%")
            if not op:
                return text, kind
            right, right_kind = self._unary()
            if op == "/" and "float" not in (kind, right_kind):
                raise _Untranslatable("a division is read only when an operand is a float: "
                                      "integer division truncates in SQLite and Postgres "
                                      "and not in DuckDB")
            kind = "float" if op == "/" else _numeric(kind, right_kind)
            text = f"({text} {op} {right})"

    def _unary(self) -> Tuple[str, Optional[str]]:
        if self._op("-"):
            text, kind = self._unary()
            return f"(-{text})", kind
        if self._op("+"):
            return self._unary()
        return self._primary()

    def _primary(self) -> Tuple[str, Optional[str]]:
        kind, value = self._peek()
        if kind == "num":
            self.pos += 1
            return value, ("float" if re.search(r"[.eE]", value) else "int")
        if kind == "str":
            self.pos += 1
            return repr(value[1:-1].replace("''", "'")), "text"
        if self._op("("):
            inner = self._or()
            self._expect_op(")")
            return inner
        if kind == "qid":
            self.pos += 1
            return self._column(value[1:-1].replace('""', '"'))
        if kind == "word":
            return self._word_term(value)
        raise _Untranslatable(f"cannot translate `{value}`")

    def _word_term(self, value: str) -> Tuple[str, Optional[str]]:
        upper = value.upper()
        if upper == "CASE":
            self.pos += 1
            return self._case()
        if upper == "NULL":
            self.pos += 1
            return "None", None
        if upper in ("TRUE", "FALSE"):
            self.pos += 1
            return upper.capitalize(), "bool"
        if self._peek(1) == ("op", "("):
            self.pos += 2
            return self._call(upper)
        self.pos += 1
        return self._column(value)

    def _column(self, name: str) -> Tuple[str, Optional[str]]:
        if name not in self.columns:
            raise _Untranslatable(f"cannot translate `{name}`: no such column")
        if not name.isidentifier() or keyword.iskeyword(name):
            raise _Untranslatable(f"the column name `{name}` is not usable in a formula")
        return name, self.columns[name]

    def _case(self) -> Tuple[str, Optional[str]]:
        branches = []
        kind: Optional[str] = None
        while self._word("WHEN"):
            condition, _ = self._or()
            if not self._word("THEN"):
                raise _Untranslatable("expected THEN")
            value, kind = self._or()
            branches.append((condition, value))
        default = self._or()[0] if self._word("ELSE") else "None"
        if not branches or not self._word("END"):
            raise _Untranslatable("only CASE WHEN ... THEN ... [ELSE ...] END is read")
        text = default
        for condition, value in reversed(branches):
            text = f"where({condition}, {value}, {text})"
        return text, kind

    def _call(self, name: str) -> Tuple[str, Optional[str]]:
        if name == "CAST":
            return self._cast()
        if name not in _FUNCTIONS:
            raise _Untranslatable(f"cannot translate the function {name.lower()}()")
        target, arity = _FUNCTIONS[name]
        args: List[Tuple[str, Optional[str]]] = []
        if not self._op(")"):
            args.append(self._or())
            while self._op(","):
                args.append(self._or())
            self._expect_op(")")
        if arity is not None and len(args) != arity:
            raise _Untranslatable(f"{name.lower()}() takes {arity} argument(s)")
        kind = {"length": "int", "upper": "text", "lower": "text"}.get(target, args[0][1]
                                                                       if args else None)
        return f"{target}({', '.join(a for a, _ in args)})", kind

    def _cast(self) -> Tuple[str, Optional[str]]:
        inner, kind = self._or()
        if not self._word("AS"):
            raise _Untranslatable("expected AS in CAST")
        type_words = []
        while self._peek()[0] in ("word", "num") or self._peek() == ("op", ","):
            type_words.append(self._peek()[1])
            self.pos += 1
        if self._op("("):
            while not self._op(")"):
                self.pos += 1
        self._expect_op(")")
        if type_words and type_words[0].upper() in _INTEGER_TYPES:
            raise _Untranslatable("a CAST to an integer rounds differently by database")
        return inner, kind


def _numeric(left: Optional[str], right: Optional[str]) -> Optional[str]:
    if left == right:
        return left
    if {left, right} == {"int", "float"}:
        return "float"
    return None


def to_formula(expression: str,
               columns: Mapping[str, Optional[str]] | set) -> Tuple[Optional[str], Optional[str]]:
    """``(formula, None)`` for an expression the formula engine evaluates, else ``(None, reason)``.

    Args:
        expression: The generated column's expression, as any of SQLite,
            Postgres or DuckDB renders it.
        columns: The table's columns, each with its Misata type (``int``,
            ``float``, ``text`` or None); a plain set means the types are unknown.
    """
    typed: Dict[str, Optional[str]] = (
        {name: None for name in columns} if not isinstance(columns, Mapping)
        else {name: _kind(t) for name, t in columns.items()})
    try:
        return _Parser(normalise(expression), typed).parse(), None
    except _Untranslatable as exc:
        return None, str(exc)


def _kind(misata_type: Optional[str]) -> Optional[str]:
    return {"int": "int", "float": "float", "text": "text", "categorical": "text",
            "boolean": "bool"}.get(misata_type or "")
