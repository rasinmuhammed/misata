"""Children per parent: "each customer has 3-5 orders", "an average of 4 orders per customer".

:func:`find_per_parent` reads every statement of how many child rows each
parent holds from the canonical sentence (see :mod:`misata.story_numbers`).
Four phrasings are read:

- "each|every <parent> has [about|exactly] <N|range|one|a single> <child>";
- "each of (them|the <parent>) has ...", "<parent> who each have ..." and
  "they each have ...";
- "<parent>, each with <N|range> <child>";
- "[about] <N|range> <child> per <parent>" and "<N|range> <child> each|apiece";
- "an average of N <child> per <parent>" and "on average N <child> per <parent>".

A phrasing that names no parent ("each of them", "they each", "2 orders
each") is read against the nearest table noun before it.

:func:`declare_per_parent` turns each statement into declarations on the
schema. A range bounds every parent's children with ``min_children`` and
``max_children`` and sizes the child table at the middle of the range; an
exact figure fixes both bounds; a mean sizes the child table at mean ×
parents. A child total the sentence states stands when the statement allows
it and refuses the statement otherwise. Only a direct relationship from the
parent's table to the child's carries a statement. A per-parent figure is
never a table total, so the count readers skip every span found here; a
count beside "each", "every" or "apiece" that states no children per parent
is found by :func:`unread_each_figures` and refused.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace

from misata.composer import singularize
from misata.interpretation import Claim, ClaimStatus, Default
from misata.schema import Relationship, SchemaConfig, Table
from misata.story_claims import lowered
from misata.story_lexicon import FUNCTION_WORDS
from misata.story_numbers import NumberExpr

Span = tuple[int, int]

NO_RELATIONSHIP_REASON = ("the schema has no relationship from {parent} to {child}, so a count "
                          "per {parent_singular} could not be declared")
CONTRADICTS_TOTAL_REASON = "{total} {child} cannot give each of {parents} {parent} {stated}"
ZERO_CHILDREN_REASON = ("no {child} for any of the {parent} leaves {child} without rows; a table "
                        "cannot be declared empty from a sentence")
CONFLICTING_REASON = "the sentence also gives {other!r} for the {child} of each {parent_singular}"
EACH_FIGURE_REASON = ("a count given for each of something is not a table total, and no parent "
                      "table holding it could be read")
NARROWED_REASON = ("the relationship from {parent} to {child} narrows which {parent} a child may "
                   "reference, so its children per {parent_singular} could not be bounded")

_VERBS = ("has|have|places|place|gets|get|owns|own|holds|hold|sees|see|makes|make|books|book")
_HEDGES = r"about|around|roughly|approximately"
_MODIFIER = rf"(?:(?P<mod>{_HEDGES}|exactly|~)\s*)?"
_EACH = re.compile(rf"\b(?P<q>each|every)\s+(?P<parent>[a-z][a-z_]*)\s+(?:{_VERBS})\s+{_MODIFIER}$")
_EACH_WITH = re.compile(rf"\b(?P<parent>[a-z][a-z_]*)\s*,?\s+(?P<q>each)\s+with\s+{_MODIFIER}$")
_EACH_OF = re.compile(rf"\b(?P<q>each)\s+of\s+(?:them|these|those|the\s+(?P<parent>[a-z][a-z_]*))\s+"
                      rf"(?:{_VERBS})\s+{_MODIFIER}$")
_WHO_EACH = re.compile(rf"\b(?P<parent>[a-z][a-z_]*)\s+(?:who|that|which)\s+(?P<q>each)\s+(?:{_VERBS})\s+"
                       rf"{_MODIFIER}$")
_THEY_EACH = re.compile(rf"\b(?:they|these|those)\s+(?P<q>each)\s+(?:{_VERBS})\s+{_MODIFIER}$")
_PREPOSED = (_EACH_WITH, _EACH_OF, _WHO_EACH, _EACH, _THEY_EACH)
_POSTPOSED = re.compile(r"\s+(?:each|apiece)\b(?!\s+with\b)")
#: "each", "every" or "apiece" a few words from a count: "each month has 400 orders".
_EACH_BEFORE = re.compile(r"(?<!out of )(?<!in )\b(?P<q>each|every)\s+(?:[a-z][a-z_]*\s+){0,3}$")
_AVERAGE = re.compile(r"\b(?P<q>an\s+average\s+of|on\s+average(?:\s+of)?)\s+$")
_HEDGE = re.compile(rf"(?:\b(?:{_HEDGES})\s+|~\s*)$")
_CHILD = re.compile(r"\s+(?P<child>[a-z][a-z_]*)(?:\s+(?P<second>[a-z][a-z_]*s)\b)?")
_PER = re.compile(r"\s+(?:per|for\s+each|each)\s+(?P<parent>[a-z][a-z_]*)\b")
_SINGLE = re.compile(r"\ba\s+single\b")
_QUANTITY_KINDS = ("count", "range")
#: Units of time: "each month has 400 orders" states a count per period, not per parent.
_PERIODS = frozenset({"second", "minute", "hour", "day", "week", "month", "quarter", "year",
                      "weekday", "weekend", "night", "morning", "evening", "season"})


@dataclass(frozen=True)
class PerParent:
    """One statement of how many children each parent holds.

    ``text`` and ``span`` are in canonical-sentence coordinates.
    ``parent_noun`` is empty when the phrasing names no parent ("they each
    have", "2 orders apiece"); the nearest table noun before it is the parent. ``low`` and
    ``high`` bound each parent's children, inclusive and equal for an exact
    figure. ``mean`` is set for an average ("an average of 4", "about 20",
    "4 orders per customer"); ``exact`` is False after a hedge such as
    "about" or "roughly".
    """

    text: str
    span: Span
    parent_noun: str
    child_noun: str
    low: int
    high: int
    mean: float | None
    exact: bool

    @property
    def is_range(self) -> bool:
        return self.mean is None and self.low != self.high


@dataclass(frozen=True)
class _Quantity:
    span: Span
    low: float
    high: float


def _quantities(text: str, numbers: Sequence[NumberExpr]) -> list[_Quantity]:
    """Counts and ranges in ``text``, with "a single" read as one."""
    found = [_Quantity(n.span, n.value, n.high if n.high is not None else n.value)
             for n in numbers if n.kind in _QUANTITY_KINDS and n.exact]
    found += [_Quantity(m.span(), 1.0, 1.0) for m in _SINGLE.finditer(text)]
    return sorted(found, key=lambda q: q.span)


def _child(text: str, at: int) -> tuple[str, int] | None:
    """The child noun after a quantity, and where it ends.

    A singular word before a plural one is read as a compound noun ("order
    items", "token prices").
    """
    m = _CHILD.match(text, at)
    if m is None:
        return None
    if m.group("second") and not m.group("child").endswith("s"):
        return f"{m.group('child')} {m.group('second')}", m.end("second")
    return m.group("child"), m.end("child")


def _statement(text: str, start: int, end: int, parent: str, child: str,
               quantity: _Quantity, *, mean: bool, hedged: bool) -> PerParent | None:
    if parent and (parent in FUNCTION_WORDS or singularize(parent) in _PERIODS):
        return None
    if singularize(child) in _PERIODS:
        return None
    low, high = quantity.low, quantity.high
    averaged = mean or hedged or not float(low).is_integer()
    if averaged and low == high:
        return PerParent(text[start:end], (start, end), parent, child, math.floor(low),
                         math.ceil(high), float(low), not hedged)
    if not (float(low).is_integer() and float(high).is_integer()):
        return None
    return PerParent(text[start:end], (start, end), parent, child, int(low), int(high), None,
                     not hedged)


def _read_at(text: str, quantity: _Quantity) -> PerParent | None:
    """The statement a quantity belongs to, or None when it states no children per parent."""
    child = _child(text, quantity.span[1])
    if child is None:
        return None
    noun, child_end = child
    before = text[:quantity.span[0]]
    for pattern in _PREPOSED:
        m = pattern.search(before)
        if m is not None:
            hedged = m.group("mod") not in (None, "exactly")
            return _statement(text, m.start("q"), child_end, m.groupdict().get("parent") or "", noun,
                              quantity, mean=False, hedged=hedged)
    per = _PER.match(text, child_end)
    if per is None or per.group("parent") in FUNCTION_WORDS:
        each = _POSTPOSED.match(text, child_end)
        if each is None:
            return None
        return _statement(text, quantity.span[0], each.end(), "", noun, quantity, mean=False, hedged=False)
    average, hedge = _AVERAGE.search(before), _HEDGE.search(before)
    start = (average.start("q") if average is not None
             else hedge.start() if hedge is not None else quantity.span[0])
    ranged = quantity.low != quantity.high
    return _statement(text, start, per.end(), per.group("parent"), noun, quantity,
                      mean=not ranged, hedged=hedge is not None)


def find_per_parent(text: str, numbers: Sequence[NumberExpr]) -> tuple[PerParent, ...]:
    """Every children-per-parent statement in the canonical sentence ``text``.

    ``numbers`` are the canonical sentence's number expressions. Statements
    never overlap; of two that would, the earlier is kept.
    """
    folded = lowered(text)
    found: list[PerParent] = []
    for quantity in _quantities(folded, numbers):
        statement = _read_at(folded, quantity)
        if statement is None or (found and statement.span[0] < found[-1].span[1]):
            continue
        found.append(replace(statement, text=text[statement.span[0]:statement.span[1]]))
    return tuple(found)


def unread_each_figures(text: str, numbers: Sequence[NumberExpr],
                        statements: Sequence[PerParent]) -> tuple[Span, ...]:
    """Spans of counts beside "each", "every" or "apiece" that no statement reads.

    Each span runs from the quantifier, or the count, to the noun after the
    count, or to "each" or "apiece" when it follows the noun.
    """
    folded = lowered(text)
    read = [s.span for s in statements]
    found: list[Span] = []
    for quantity in _quantities(folded, numbers):
        if within(quantity.span[0], read):
            continue
        child = _child(folded, quantity.span[1])
        end = child[1] if child is not None else quantity.span[1]
        before = _EACH_BEFORE.search(folded, 0, quantity.span[0])
        after = _POSTPOSED.match(folded, end)
        if before is not None:
            found.append((before.start("q"), end))
        elif after is not None:
            found.append((quantity.span[0], after.end()))
    return tuple(found)


def within(position: int, spans: Sequence[Span]) -> bool:
    """Whether ``position`` lies inside one of ``spans``."""
    return any(start <= position < end for start, end in spans)


# --- declarations ----------------------------------------------------------------

_GROWN_WITH = ", grown with "


def is_growth_note(default: Default) -> bool:
    """Whether ``default`` is the note :func:`resize_table` writes for a child it grew."""
    return default.column is None and _GROWN_WITH in default.value


def resize_table(schema: SchemaConfig, table: Table, rows: int,
                 stated: Collection[str] = ()) -> list[Default]:
    """Set ``table``'s row count, widening unique integer key ranges sized for the old count.

    A child the template owes ``min_children`` rows per row of ``table``
    grows with it when it would otherwise be too small to give each its
    children, keeping its rows per parent; a child whose count the
    sentence states (``stated``) keeps it, and feasibility names the clash.
    Returns a note for each child grown, for the interpretation's defaults.
    """
    notes: list[Default] = []
    before = table.row_count
    table.row_count = rows
    for col in (schema.columns or {}).get(table.name, []):
        p = col.distribution_params or {}
        if (col.unique and col.type == "int" and isinstance(p.get("min"), (int, float))
                and isinstance(p.get("max"), (int, float)) and p["max"] - p["min"] + 1 < rows):
            p["max"] = int(p["min"]) + rows
    for rel in schema.relationships:
        child = schema.get_table(rel.child_table)
        if (rel.parent_table != table.name or not rel.min_children or child is None
                or child is table or child.name in stated
                or child.row_count >= rel.min_children * rows):
            continue
        per_parent = child.row_count / before if before else rel.min_children
        grown = max(rel.min_children * rows, round(per_parent * rows))
        notes.append(Default(table=child.name, column=None, value=(
            f"{grown} rows{_GROWN_WITH}{table.name} to {rows} rows: at least "
            f"{rel.min_children} per {singularize(table.name)}, kept at {per_parent:.4g} per "
            f"{singularize(table.name)}")))
        notes += resize_table(schema, child, grown, stated)
    return notes


def _stated_figure(statement: PerParent) -> str:
    if statement.mean is not None:
        return f"an average of {statement.mean:g}"
    if statement.is_range:
        return f"{statement.low} to {statement.high}"
    return f"exactly {statement.low}"


def _declaration(parent: str, child: str, statement: PerParent) -> str:
    singular = singularize(parent)
    if statement.mean is not None:
        return f"{parent}→{child}: {statement.mean:g} per {singular} on average"
    if statement.is_range:
        return f"{parent}→{child}: {statement.low} to {statement.high} per {singular}"
    return f"{parent}→{child}: {statement.low} per {singular}"


def _refused(statement: PerParent, reason: str, table: str | None) -> Claim:
    return Claim(text=statement.text, span=statement.span, kind="relationship",
                 status="not_honored", table=table, stated=_stated_figure(statement),
                 reason=reason)


_NOUN = re.compile(r"[a-z][a-z_]*")


def _antecedent(sentence: str, statement: PerParent, child: str | None,
                noun_table: Callable[[str], str | None]) -> str | None:
    """The table of the nearest noun before ``statement`` that names a table other than the child."""
    for word in reversed(_NOUN.findall(lowered(sentence[:statement.span[0]]))):
        table = noun_table(word)
        if table is not None and table != child:
            return table
    return None


def _link(schema: SchemaConfig, statement: PerParent, noun_table: Callable[[str], str | None],
          sentence: str) -> tuple[Relationship | None, str, str]:
    """The direct relationship the statement names, with its parent and child table names."""
    child = noun_table(statement.child_noun.replace(" ", "_"))
    if child is None and " " in statement.child_noun:
        child = noun_table(statement.child_noun.split()[0])
    parent = (noun_table(statement.parent_noun) if statement.parent_noun
              else _antecedent(sentence, statement, child, noun_table))
    rel = next((r for r in schema.relationships
                if r.parent_table == parent and r.child_table == child), None)
    return rel, parent or statement.parent_noun or "the parent", child or statement.child_noun


def _child_rows(statement: PerParent, parents: int, stated: int | None) -> tuple[int, bool] | None:
    """The child table's rows and whether they are the sentence's own total; None on a contradiction."""
    from misata.simulator import round_half_up

    if statement.mean is not None:
        rows = round_half_up(statement.mean * parents)
        if stated is None:
            return rows, False
        return (stated, True) if stated == rows else None
    if stated is not None:
        return (stated, True) if statement.low * parents <= stated <= statement.high * parents else None
    return round_half_up(parents * (statement.low + statement.high) / 2), False


def _mean_status(mean: float, exact: bool, rows: int, parents: int,
                 singular: str) -> tuple[ClaimStatus, str | None]:
    if not exact:
        return "interpreted", f"an approximate figure read as {mean:g} per {singular}"
    if rows != mean * parents:
        return "interpreted", (f"{rows} rows give {rows / parents:.4g} per {singular}, the nearest "
                               f"whole number of rows to {mean:g}")
    return "honored", None


def _declare_one(schema: SchemaConfig, statement: PerParent,
                 noun_table: Callable[[str], str | None],
                 stated_counts: Mapping[str, int], sentence: str) -> tuple[Claim, list[Default]]:
    rel, parent, child = _link(schema, statement, noun_table, sentence)
    singular = singularize(parent)
    parent_table, child_table = schema.get_table(parent), schema.get_table(child)
    if rel is None or parent_table is None or child_table is None:
        return _refused(statement, NO_RELATIONSHIP_REASON.format(
            parent=parent, child=child, parent_singular=singular), None), []
    if statement.high == 0:
        return _refused(statement, ZERO_CHILDREN_REASON.format(parent=parent, child=child), child), []
    narrowed = (rel.filters or rel.partition_by or rel.min_children_when
                or rel.parent_table == rel.child_table)
    if narrowed and statement.mean is None:
        return _refused(statement, NARROWED_REASON.format(
            parent=parent, child=child, parent_singular=singular), child), []
    parents = parent_table.row_count
    stated = stated_counts.get(child)
    sized = _child_rows(statement, parents, stated)
    if sized is None:
        return _refused(statement, CONTRADICTS_TOTAL_REASON.format(
            total=stated, child=child, parents=parents, parent=parent,
            stated=_stated_figure(statement)), child), []
    rows, own_total = sized
    notes = resize_table(schema, child_table, rows, stated_counts)
    params: dict[str, object] = {"parent": parent, "parent_key": rel.parent_key,
                                 "child_key": rel.child_key}
    status: ClaimStatus = "honored"
    reason: str | None = None
    default: Default | None = None
    if statement.mean is not None:
        params["mean"] = statement.mean
        status, reason = _mean_status(statement.mean, statement.exact, rows, parents, singular)
    else:
        params.update(min=statement.low, max=statement.high)
        bounded = Relationship.model_validate({**rel.model_dump(exclude_unset=True),
                                               "min_children": statement.low, "max_children": statement.high})
        schema.relationships[schema.relationships.index(rel)] = bounded
        if statement.is_range and not own_total:
            mid = (statement.low + statement.high) / 2
            default = Default(table=child, column=None, value=(
                f"{rows} rows, {mid:g} per {singular}, the middle of "
                f"{statement.low}-{statement.high}"))
    claim = Claim(text=statement.text, span=statement.span, kind="relationship", status=status,
                  declaration=_declaration(parent, child, statement), table=child,
                  stated=_stated_figure(statement), reason=reason, params=params)
    return claim, ([default] if default is not None else []) + notes


def _conflicts(schema: SchemaConfig, statements: Sequence[PerParent],
               noun_table: Callable[[str], str | None], sentence: str) -> dict[Span, Claim]:
    """A refusal for each statement whose link another statement gives a different figure."""
    by_link: dict[tuple[str, str], list[PerParent]] = {}
    for statement in statements:
        _, parent, child = _link(schema, statement, noun_table, sentence)
        by_link.setdefault((parent, child), []).append(statement)
    refused: dict[Span, Claim] = {}
    for (parent, child), stated in by_link.items():
        if len({(s.low, s.high, s.mean) for s in stated}) < 2:
            continue
        for statement in stated:
            other = next(s for s in stated if (s.low, s.high, s.mean) != (statement.low, statement.high,
                                                                         statement.mean))
            refused[statement.span] = _refused(statement, CONFLICTING_REASON.format(
                other=other.text, child=child, parent_singular=singularize(parent)), child)
    return refused


def declare_per_parent(schema: SchemaConfig, statements: Sequence[PerParent],
                       noun_table: Callable[[str], str | None],
                       stated_counts: Mapping[str, int], sentence: str = "",
                       ) -> tuple[list[Claim], list[Default]]:
    """Declare each statement on ``schema`` in place; return its claims and the defaults it chose.

    ``noun_table`` maps a noun to the table it names, and ``stated_counts``
    holds the row counts the sentence states outright, by table.
    ``sentence`` is the canonical sentence the statements were read from,
    where a statement naming no parent finds its antecedent. Statements
    are declared in sentence order, so a parent table sized by an earlier
    statement is read at its new size. Two statements giving one link
    different figures are both refused; a statement repeated as written
    holds once.
    """
    claims: list[Claim] = []
    defaults: list[Default] = []
    conflicts = _conflicts(schema, statements, noun_table, sentence)
    for statement in statements:
        if statement.span in conflicts:
            claims.append(conflicts[statement.span])
            continue
        claim, chosen = _declare_one(schema, statement, noun_table, stated_counts, sentence)
        claims.append(claim)
        defaults += chosen
    return claims, defaults
