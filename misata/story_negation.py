"""Absence stated in a sentence: "no refunds", "without churn", "none of them churned".

:func:`find_negations` reads every phrase that states something never
happens from the canonical sentence (see :mod:`misata.story_numbers`).
These phrasings are read:

- "no|zero|without <words>": "no refunds", "zero fraud", "no failed transactions";
- a list under one cue, "neither ... nor" included: "no failed or reversed
  transactions" negates "failed transactions" and "reversed transactions";
- "nobody <verb>", "no one <verb>": "nobody churns";
- "no <noun> (is|are|was|were|get|gets) <participle>": "no orders are cancelled";
- "none of (them|the <noun>) [verb] <word>": "none of them churned";
- "never <word>" and "(is|are|was|were) not <word>": "orders that are never returned".

A list joined by "or" or "nor" is always negated whole. One joined by "and"
or a bare comma is negated whole only while every member before it is a
single choice label sharing the last member's noun ("no cancelled and
returned orders"); otherwise "and" starts a new fact ("no refunds and
pending orders").

Phrases that only look negative ("no more than 5%", "not only", "a no-code
platform", "no longer") are not negations.

:func:`read_negation` decides what a negation states about a schema. A rate
noun carried by a boolean column states a rate of 0; a rate noun carried by
a label, or a choice label named in the phrase, removes that label from its
column. A label that a lifecycle or a parent's flag sets cannot be removed,
a negated table cannot be emptied from a sentence, and a negated fact
nothing in the schema carries is refused.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from misata.composer import singularize
from misata.schema import SchemaConfig
from misata.story_attributes import choice_labels
from misata.story_claims import clause_bounds
from misata.story_lexicon import FUNCTION_WORDS

Span = tuple[int, int]
Target = tuple[str, str]

NegationCue = Literal["no", "zero", "without", "neither", "none", "nobody", "never", "not"]

#: Phrases that begin with a negation cue and negate nothing.
NOT_NEGATIONS: tuple[str, ...] = ("no more than", "no less than", "no fewer than", "not only",
                                  "no-code", "no code", "nothing but", "no longer", "not just")

NEGATION_REASON = "nothing in the schema carries {target!r}, so its absence could not be declared"
NEGATED_TABLE_REASON = "a table cannot be declared empty or filtered from a sentence; declare it in a schema"
DERIVED_REASON = "{target!r} is set by {source}, so its absence could not be declared"
CONFLICT_REASON = "the sentence also gives {table}.{column}={value} as {other!r}"
LAST_LABEL_REASON = "{table}.{column} has no other value, so {target!r} cannot be removed from it"

#: The most words a "no <words>" phrase reads.
PHRASE_WORDS = 4

_WORD = r"[a-z][a-z'-]*"
_AUXILIARY = r"(?:is|are|was|were|be|been|get|gets|got|ever|have|has)"
_PREDICATE = re.compile(rf"\bno\s+(?P<scope>{_WORD})\s+(?:{_AUXILIARY}\s+)+(?P<target>{_WORD})")
_NONE = re.compile(rf"\bnone\s+of\s+(?:them|these|those|the\s+(?P<scope>{_WORD}))\s+"
                   rf"(?:{_AUXILIARY}\s+)*(?P<target>{_WORD})")
_NOBODY = re.compile(rf"\b(?P<cue>nobody|no\s+one)\s+(?:{_AUXILIARY}\s+)*(?P<target>{_WORD})")
_NEVER = re.compile(rf"\b(?:(?P<cue>never)|(?:is|are|was|were|do|does|did)\s+(?P<not>not))\s+"
                    rf"(?:{_AUXILIARY}\s+)*(?P<target>{_WORD})")
_CUE = re.compile(r"\b(?P<cue>no|zero|without|neither)\s+(?=[a-z])")
_JOIN = re.compile(r"\s*(?:,\s*(?:(?P<word>and|or|nor)\b)?|(?P<bare>and|or|nor)\b)\s*")
_PHRASE_WORD = re.compile(rf"\s*({_WORD})")
_EXCEPTIONS = re.compile(r"\b(?:" + "|".join(re.escape(p).replace(r"\ ", r"\s+") for p in NOT_NEGATIONS) + r")\b")
_STOPS = FUNCTION_WORDS | {"and", "or", "nor", "but", "not", "no", "zero", "without", "never", "neither"}


@dataclass(frozen=True)
class Negation:
    """One phrase stating that something never happens.

    ``target`` is the negated words, lower case: "refunds", "churned",
    "failed transactions". ``scope`` is a table noun the sentence names
    separately from them: "orders" in "no orders are cancelled".
    """

    text: str
    span: Span
    cue: NegationCue
    target: str
    scope: str | None = None


def _phrase(text: str, start: int) -> Span | None:
    """The words a "no" phrase negates, from ``start``: up to ``PHRASE_WORDS`` words before a stop word."""
    end, count = start, 0
    while count < PHRASE_WORDS:
        word = _PHRASE_WORD.match(text, end)
        if word is None or word.group(1) in _STOPS or (count and text[end:word.start(1)].strip()):
            break
        end, count = word.end(1), count + 1
    return (start, end) if count else None


_CUES: dict[str, NegationCue] = {
    "no": "no", "zero": "zero", "without": "without", "neither": "neither", "none": "none",
    "nobody": "nobody", "never": "never", "not": "not",
}


def _cue(word: str) -> NegationCue:
    """``word`` as a negation cue; the patterns only ever capture listed cues."""
    return _CUES[word.lower()]


def _members(text: str, start: int, is_label: Callable[[str], bool]) -> list[Span]:
    """The phrases a cue negates from ``start``: one, or each member of a list joined under it."""
    first = _phrase(text, start)
    if first is None:
        return []
    members = [first]
    while (join := _JOIN.match(text, members[-1][1])) is not None and join.end() > members[-1][1]:
        member = _phrase(text, join.end())
        if member is None:
            break
        if (join.group("word") or join.group("bare")) not in ("or", "nor") and not all(
                len(words := text[s:e].split()) == 1 and is_label(words[0]) for s, e in members):
            break
        members.append(member)
    return members


def _list_negations(text: str, cue: re.Match[str], is_label: Callable[[str], bool]) -> list[Negation]:
    """A negation for each member of the list ``cue`` opens, single words sharing the last member's noun."""
    members = _members(text, cue.end(), is_label)
    if not members:
        return []
    noun = text[members[-1][0]:members[-1][1]].split()[1:] if len(members) > 1 else []
    found = []
    for index, (start, end) in enumerate(members):
        words = text[start:end].split()
        target = " ".join(words + noun if len(words) == 1 and index < len(members) - 1 else words)
        span = (cue.start() if index == 0 else start, end)
        found.append(Negation(text[span[0]:span[1]], span, _cue(cue.group("cue")), target))
    return found


def _matches(text: str, is_label: Callable[[str], bool]) -> list[Negation]:
    """Every negation each phrasing reads, before overlaps are resolved."""
    found: list[Negation] = []
    for pattern, cue in ((_NOBODY, "nobody"), (_PREDICATE, "no"), (_NONE, "none"), (_NEVER, None)):
        for m in pattern.finditer(text):
            named = m.groupdict()
            kind = _cue(cue or ("never" if named.get("cue") else "not"))
            found.append(Negation(m.group(0), m.span(), kind, m.group("target"), named.get("scope")))
    for m in _CUE.finditer(text):
        found.extend(_list_negations(text, m, is_label))
    return found


def _no_label(word: str) -> bool:
    return False


def find_negations(text: str, is_label: Callable[[str], bool] = _no_label) -> tuple[Negation, ...]:
    """Every negation in ``text``, lower case, in sentence order; none overlap.

    ``is_label`` tells whether a word is a choice label, which decides how
    far a list joined by "and" is negated. A phrasing listed earlier in the
    module docstring wins over a later one that reads the same words, and a
    phrase in :data:`NOT_NEGATIONS` is never read.
    """
    taken = [m.span() for m in _EXCEPTIONS.finditer(text)]
    kept: list[Negation] = []
    for negation in _matches(text, is_label):
        start, end = negation.span
        if any(s < end and start < e for s, e in taken):
            continue
        taken.append(negation.span)
        kept.append(negation)
    return tuple(sorted(kept, key=lambda n: n.span))


# --- what a negation states about a schema ------------------------------------

@dataclass(frozen=True)
class NegatedFact:
    """What one negation declares, or why it declares nothing.

    A ``flag`` fact declares ``table.column`` at a rate of 0 for ``value``;
    any other fact with a table removes the label ``value`` from
    ``table.column``. ``reason`` is set when the negation is refused.
    """

    negation: Negation
    span: Span
    table: str | None = None
    column: str | None = None
    value: Any = None
    flag: bool = False
    reason: str | None = None

    @property
    def target(self) -> Target:
        return str(self.table), str(self.column)


@dataclass(frozen=True)
class NegationContext:
    """What :func:`read_negation` needs from the parser.

    ``rate_spec`` maps a word to the rate concept it is a form of;
    ``rate_target`` gives the column carrying a concept, trying a table
    first when one is named; ``noun_table`` maps a noun to its table;
    ``derived_by`` names what sets ``table.column`` to a value, if anything;
    ``starved_by`` gives why removing a value would leave a ledger nothing to
    post, if it would.
    """

    sentence: str
    noun_table: Callable[[str], str | None]
    rate_spec: Callable[[str], Mapping[str, Any] | None]
    rate_target: Callable[[Mapping[str, Any], str | None], Target | None]
    derived_by: Callable[[str, str, Any], str | None]
    starved_by: Callable[[str, str, Any], str | None] = lambda table, column, value: None


def _words(negation: Negation) -> list[str]:
    return negation.target.split()


def _named_table(negation: Negation, context: NegationContext) -> str | None:
    """The table the negation names: its scope, else a noun among its words."""
    for word in ([negation.scope] if negation.scope else []) + _words(negation):
        table = context.noun_table(word)
        if table is not None:
            return table
    return None


def _refused(negation: Negation, reason: str, span: Span | None = None) -> NegatedFact:
    return NegatedFact(negation, span or negation.span, reason=reason)


def _rate_fact(negation: Negation, schema: SchemaConfig, context: NegationContext,
               prefer: str | None) -> NegatedFact | None:
    """The fact a rate noun among the negated words states, if a column carries it."""
    spec = next((s for w in _words(negation) if (s := context.rate_spec(w)) is not None), None)
    target = context.rate_target(spec, prefer) if spec is not None else None
    if spec is None or target is None:
        return None
    table, column = target
    col = next(c for c in schema.get_columns(table) if c.name == column)
    if col.type == "boolean":
        return NegatedFact(negation, negation.span, table, column, spec["true_value"], flag=True)
    return _label_fact(negation, schema, context, table, column,
                       spec.get("column_true_values", {}).get(column, spec["true_value"]))


def _label_fact(negation: Negation, schema: SchemaConfig, context: NegationContext,
                table: str, column: str, value: Any) -> NegatedFact:
    """The removal of ``value`` from ``table.column``, unless something sets it or it is the last value."""
    source = context.derived_by(table, column, value)
    if source is not None:
        return _refused(negation, DERIVED_REASON.format(target=negation.target, source=source))
    starved = context.starved_by(table, column, value)
    if starved is not None:
        return _refused(negation, starved)
    col = next(c for c in schema.get_columns(table) if c.name == column)
    if list((col.distribution_params or {}).get("choices") or []) == [value]:
        return _refused(negation, LAST_LABEL_REASON.format(table=table, column=column, target=negation.target))
    return NegatedFact(negation, negation.span, table, column, value)


def _choice_fact(negation: Negation, schema: SchemaConfig, context: NegationContext,
                 prefer: str | None) -> NegatedFact | None:
    """The removal of the longest choice label among the negated words, from one column."""
    labels = choice_labels(schema)
    words = _words(negation)
    phrases = [" ".join(words[i:j]) for i in range(len(words)) for j in range(len(words), i, -1)]
    label = max((p for p in phrases if p in labels), key=len, default=None)
    if label is None:
        return None
    choices = labels[label]
    preferred = [c for c in choices if c.table == prefer]
    candidates = preferred or choices
    if len({c.target for c in candidates}) != 1:
        return None
    choice = candidates[0]
    return _label_fact(negation, schema, context, choice.table, choice.column, choice.value)


def read_negation(negation: Negation, schema: SchemaConfig, context: NegationContext) -> NegatedFact:
    """What ``negation`` declares on ``schema``, or why it is refused.

    A rate noun a column carries is tried first, then a choice label among
    the negated words, then a table noun. A negated table is refused with
    the rest of its clause ("no sellers from outside the US").
    """
    prefer = _named_table(negation, context)
    fact = _rate_fact(negation, schema, context, prefer) or _choice_fact(negation, schema, context, prefer)
    if fact is not None:
        return fact
    if negation.cue in ("no", "zero", "without", "neither") and negation.scope is None and prefer is not None:
        clause_end = clause_bounds(context.sentence, *negation.span)[1]
        end = len(context.sentence[:clause_end].rstrip())
        return _refused(negation, NEGATED_TABLE_REASON, (negation.span[0], max(end, negation.span[1])))
    return _refused(negation, NEGATION_REASON.format(target=negation.target))


def word_forms(word: str) -> tuple[str, ...]:
    """``word`` and its singular, as a rate noun's forms are matched: "churns" also reads as "churn"."""
    return tuple(dict.fromkeys((word, singularize(word), word.removesuffix("s"))))
