"""Trend phrases in a sentence, and what they are about.

A trend phrase ("Q4 spike", "summer slump", "doubled by December", "high
churn") shapes an outcome curve. When the template builds no curve, or the
phrase is about a measure the curve does not carry ("churn spikes in Q3" on
a revenue curve), the phrase cannot be applied. This module finds such
phrases and the subject each names, so the parser can report them instead of
dropping them or applying them to the wrong column.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

Span = tuple[int, int]

_MONTHS = (r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
           r"|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?")
_PERIOD = (rf"(?:{_MONTHS}|q[1-4]|summer|winter|spring|autumn|fall|year[- ]end|end[- ]of[- ](?:the[- ])?year"
           r"|holidays?|overnight|night|mornings?|evenings?|weekends?|weekdays?|lunchtime)")

#: Word forms of an overall growth multiplier: "doubled", "revenue doubles", "will triple".
_MULTIPLIER = r"(?:doubl|tripl|quadrupl|halv)(?:e|es|ed|ing)\b|twice\b"
_MULTIPLIER_FACTORS = (("doubl", 2.0), ("twice", 2.0), ("tripl", 3.0), ("quadrupl", 4.0), ("halv", 0.5))

#: Words that describe a change over time wherever they stand.
_TREND = (r"spik(?:e|es|ed|ing)|surg(?:e|es|ed|ing)|peak(?:s|ed|ing)?|slump(?:s|ed|ing)?"
          r"|dip(?:s|ped|ping)?|boom(?:s|ed|ing)?|crash(?:es|ed|ing)?|declin(?:e|es|ed|ing)"
          r"|drop(?:s|ped|ping)?|spree|lulls?|bumps?|rush(?:es|ed)?|slowdowns?|jump(?:s|ed)?"
          rf"|plung(?:e|es|ed)|soar(?:s|ed|ing)?|{_MULTIPLIER}")
#: Words that describe a change over time only next to a period or a rate noun:
#: "strong Q4" and "high churn" are trends, "high-value customers" is not.
_LEVEL = r"high|low|strong|weak|slow|flat|push"

#: Nouns a trend word forms a compound with, naming a thing rather than a
#: change: "surge pricing", "peak hours", "rush hour". A hyphenated compound
#: ("drop-off") names a thing too. "Peak season" is not among them: it names
#: when the measure is highest, which is a trend.
_COMPOUND_NOUNS = r"pric(?:e|es|ing)|hours?|times?|fees?|loads?|rooms?|beds?|shifts?|entry|digits?|clicks?"
_NOT_COMPOUND = rf"(?!-[a-z])(?!\s+(?:{_COMPOUND_NOUNS})\b)"
_SEASON = r"(?:\s+seasons?\b)?"
MULTIPLIER_RE = re.compile(rf"\b(?:{_MULTIPLIER}){_NOT_COMPOUND}")
#: What a sentence may name between an event and its trend word: "Black Friday GMV spike".
_MEASURES = (r"gmv|sales|revenue|mrr|arr|orders?|volume|traffic|signups?|sign-ups?|bookings?|demand"
             r"|spend(?:ing)?|transactions?|enrol(?:l)?ments?|subscriptions?|usage|deals?|claims?|activity")

_AFTER = rf"(?:(?:\s+[a-z-]+){{0,2}}?\s+(?:in|during|through|by)\s+{_PERIOD}\b)"
_STANDALONE = re.compile(rf"(?:\b{_PERIOD}\s+)?\b(?:{_TREND})\b{_NOT_COMPOUND}{_SEASON}{_AFTER}?")
_ANCHORED = re.compile(
    rf"\b{_PERIOD}\s+(?:{_LEVEL})\b"
    rf"|\b(?:{_LEVEL})\s+{_PERIOD}\b"
    rf"|\b(?:{_LEVEL})\b{_AFTER}"
)
_WORD_BEFORE = re.compile(r"([a-z]+)[\s-]+$")
_TREND_AFTER = re.compile(rf"(?:\s+(?:{_MEASURES})){{0,2}}\s+(?:{_TREND})\b{_NOT_COMPOUND}")
_MEASURES_BEFORE = re.compile(rf"(?:\b(?:{_MEASURES})\s+){{1,2}}$")


#: What a multiplier word compares with when it relates two things rather than
#: the start and end of the curve: "double Q3", "twice as fast", "twice that of 2023".
_COMPARED = re.compile(
    rf"\s+(?:as\s+[a-z]+(?:\s+as\s+\S+)?|that\s+of\s+\S+|what\s+\S+(?:\s+\S+)?"
    rf"|(?:the\s+)?(?:(?:{_PERIOD}|last|previous|prior)\b(?:\s+[a-z]+)?|\$?\d\S*))")


#: A per-period frequency after a multiplier word: "twice a week", "doubling every quarter".
_FREQUENCY = re.compile(
    r"\s+(?:(?:a|an|per|every|each)\s+(?P<unit>day|week|month|quarter|year)\b"
    r"|(?P<adverb>daily|weekly|monthly|quarterly|yearly|annually)\b)")
_ADVERB_UNITS = {"daily": "day", "weekly": "week", "monthly": "month", "quarterly": "quarter",
                 "yearly": "year", "annually": "year"}


def frequency(text: str, span: Span) -> tuple[Span, str] | None:
    """``span`` widened over the per-period frequency after a multiplier word, and its unit.

    "twice a week" counts how often something happens, and "doubling every
    quarter" compounds per period; neither relates the curve's first and
    last months, so neither is an overall growth multiplier.
    """
    match = _FREQUENCY.match(text, span[1])
    if match is None:
        return None
    unit = match.group("unit") or _ADVERB_UNITS[match.group("adverb")]
    return (span[0], match.end()), unit


def multiplier_factor(word: str) -> float:
    """The factor a multiplier word stands for: 2 for "doubles", 0.5 for "halved"."""
    return next(f for stem, f in _MULTIPLIER_FACTORS if word.lower().startswith(stem))


def comparison(text: str, span: Span) -> Span | None:
    """``span`` widened over what a multiplier word compares with, or None when it compares nothing.

    "Q4 revenue is double Q3" relates two periods, not the curve's start and
    end, so it is not an overall growth multiplier.
    """
    match = _COMPARED.match(text, span[1])
    return (span[0], match.end()) if match is not None else None


def _merged(spans: Iterable[Span]) -> list[Span]:
    merged: list[Span] = []
    for start, end in sorted(spans):
        # Phrases one space apart are one phrase: "back to school surge".
        if merged and start <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def through_trend_word(text: str, span: Span) -> Span:
    """``span`` widened over the trend word that completes it: "Black Friday" in "Black Friday GMV spike".

    Only measure nouns ("GMV", "sales", "revenue"), at most two, may stand
    between; a connector, a comma or another period ends the phrase, so
    "Black Friday and summer slump" stays two phrases.
    """
    match = _TREND_AFTER.match(text, span[1])
    return (span[0], match.end()) if match is not None else span


def through_measures_before(text: str, span: Span) -> Span:
    """``span`` widened back over the measure nouns it is about: "spike" in "sales spike".

    At most two measure nouns, each one space apart, are taken.
    """
    match = _MEASURES_BEFORE.search(text, 0, span[0])
    return (match.start(), span[1]) if match is not None else span


def trend_spans(text: str, known: Sequence[Span] = ()) -> list[Span]:
    """Every trend phrase in ``text`` (lower case), merged with the ``known`` spans.

    A level word ("high", "strong") counts only beside a period; callers add
    the level-and-rate-noun phrases of :func:`level_with_subject` through
    ``known``, together with the readings the curve extractors made.
    """
    spans = [m.span() for m in _STANDALONE.finditer(text)]
    spans += [m.span() for m in _ANCHORED.finditer(text)]
    return _merged([*spans, *known])


def level_with_subject(text: str, subjects: Iterable[str]) -> list[Span]:
    """``high churn``, ``low fraud``: a level word directly before a rate noun."""
    nouns = "|".join(sorted((re.escape(s) for s in subjects), key=len, reverse=True))
    if not nouns:
        return []
    return [m.span() for m in re.finditer(rf"\b(?:{_LEVEL})\s+(?:{nouns})\b", text)]


def subject_of(text: str, span: Span, subjects: Iterable[str]) -> str | None:
    """The rate noun a trend phrase is about: inside the phrase or the word just before it."""
    words = set(subjects)
    inside: list[str] = [w for w in re.findall(r"[a-z]+", text[span[0]:span[1]]) if w in words]
    if inside:
        return inside[0]
    before = _WORD_BEFORE.search(text, 0, span[0])
    if before is not None and before.group(1) in words:
        return str(before.group(1))
    return None
