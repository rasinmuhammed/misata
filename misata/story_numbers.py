"""Number expressions in a sentence, and the sentence with each written in canonical digits.

People write figures in many ways: ``3,500``, ``2.5k``, ``1.5 million``,
``two thousand``, ``a dozen``, ``a few hundred``, ``one in ten``, ``a third
of``, ``3-5``, ``$50k``, ``12 percent``. :func:`find_numbers` reads each of
them into a :class:`NumberExpr` with its span, kind and value.
:func:`canonical_sentence` rewrites the sentence so that every count, money
amount, percentage and fraction is plain digits (``2000``, ``$50000``,
``12%``, ``10%``), and keeps a map from each position of the rewritten text
back to the text as written, so readers that only understand digits can run
on the canonical text and still report spans the writer recognises.

A fraction or a couple of a scale word is read as a multiple of it: "half
a million" is 500000, "a quarter million" 250000, and "a couple hundred"
200, a vague quantity like "a few hundred". One that is not a whole number
("a third of a million") is a ``partial`` expression, left as written and
refused by the parser.

Ranges, years and multipliers are read but left as written. Digits inside a
word (``B2B``, ``Web3``, ``Q3``) and number words in idioms (``no one``,
``one of``, ``a hundred percent sure``) are not quantities.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from typing import Literal

Span = tuple[int, int]
NumberKind = Literal["count", "percent", "fraction", "range", "year", "money", "multiplier", "partial"]


@dataclass(frozen=True)
class NumberExpr:
    """One number expression: what was written, where, and what it means.

    ``value`` is a range's low end, and a percentage or fraction as a share
    in ``[0, 1]``. ``exact`` is False for a vague quantity such as "a few
    hundred", whose value is a conventional reading. ``canonical`` is the
    text the canonical sentence holds in its place, or ``""`` when the
    expression is kept as written.
    """

    text: str
    span: Span
    kind: NumberKind
    value: float
    high: float | None = None
    exact: bool = True
    canonical: str = ""


@dataclass(frozen=True)
class Canonical:
    """A sentence with its figures in canonical digits, and where each position came from.

    ``origin`` holds ``len(text) + 1`` positions into the written sentence:
    ``origin[i]`` is the written position that canonical position ``i``
    stands for, and the last entry is the written sentence's length. The
    position just after a rewritten expression maps to the end of what was
    written, so a span that ends with the expression ends after its words.
    ``numbers`` carry spans in canonical coordinates and their text as
    written.
    """

    text: str
    origin: tuple[int, ...]
    numbers: tuple[NumberExpr, ...]

    def written_span(self, span: Span) -> Span:
        """The span of the written sentence that canonical ``span`` stands for."""
        return self.origin[span[0]], self.origin[span[1]]


# --- vocabulary --------------------------------------------------------------

_UNITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
         "eighty": 80, "ninety": 90}
_SCALES = {"hundred": 100, "thousand": 1_000, "million": 1_000_000, "billion": 1_000_000_000}
_SUFFIXES = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000, "bn": 1_000_000_000}
_DENOMINATORS = {"half": 2, "halves": 2, "third": 3, "thirds": 3, "quarter": 4, "quarters": 4,
                 "fifth": 5, "fifths": 5}

#: The largest number written in words that is read; a longer run of number words states no quantity.
_LARGEST = 10**15
_NUMBER_WORDS = {**_UNITS, **_TENS, **_SCALES, "dozen": 12}
_WORD = r"(?:" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True)) + r")"
_SCALE = r"(?:hundred|thousand|million|billion)"
_DIGITS = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_FIGURE = r"(?:\d{1,3}(?:,\d{3})+|\d+)"

# A run of number words joined by spaces, hyphens or "and", optionally opened
# by the article "a" or "an" before a scale word ("a thousand", "a dozen").
_WORD_RUN = re.compile(
    r"(?<![\w-])(?:an?\s+(?=(?:dozen|" + _SCALE + r")\b))?" + _WORD
    + r"(?:(?:\s+and\s+|\s+|-)" + _WORD + r")*(?![\w])",
    re.IGNORECASE,
)
_SUFFIXED = re.compile(r"(?<![\w.$])(" + _DIGITS + r")(bn|[kmb])(?![a-z])", re.IGNORECASE)
_DIGITS_SCALE = re.compile(r"(?<![\w.$])(" + _DIGITS + r")\s+(" + _SCALE + r")\b", re.IGNORECASE)
_PLAIN = re.compile(r"(?<![\w.$/:-])" + _DIGITS + r"(?![\w%/:-]|\.\d)")
_PERCENT = re.compile(r"(?<![\w.])(" + _DIGITS + r"|" + _WORD + r"(?:[\s-]+" + _WORD + r")*)"
                      r"(\s?%|\s*(?:per\s?cent|pct)\b)", re.IGNORECASE)
_MONEY = re.compile(r"\$\s?(" + _DIGITS + r")(?:(bn|[kmb])(?![a-z])|\s+(" + _SCALE + r")\b)?"
                    r"|(?<![\w.$])(" + _DIGITS + r")(bn|[kmb])?\s+(?:dollars|usd)\b", re.IGNORECASE)
_MULTIPLIER = re.compile(r"(?<![\w.$])(\d+(?:\.\d+)?)x(?![a-z\d])", re.IGNORECASE)
_ONE_IN = re.compile(r"(?<![\w-])(?:one|1)\s+(?:in|out\s+of)\s+(?:every\s+)?(" + _FIGURE + r"|"
                     + _WORD + r"(?:[\s-]+" + _WORD + r")*)(?![\w])", re.IGNORECASE)
_WORD_FRACTION = re.compile(
    r"(?<![\w-])(a|an|one|two|three|four)\s+(half|thirds?|quarters?|fifths?)(?=\s+of\b)"
    r"|(?<![\w-])(half)(?=\s+of\b)", re.IGNORECASE)
_RANGE_BOUND = r"(" + _FIGURE + r"|" + _WORD + r"(?:-" + _WORD + r")?)"
_RANGE = re.compile(
    r"(?<![\w.$-])(?:(between)\s+" + _RANGE_BOUND + r"\s+and\s+" + _RANGE_BOUND
    + r"|" + _RANGE_BOUND + r"\s*(?:[-–]|\s+to\s+)\s*" + _RANGE_BOUND + r")(?![\w%.-])",
    re.IGNORECASE)
_YEAR = re.compile(r"(?<![\w.$,/-])((?:19|20)\d\d)(?![\w%/-]|[.,]\d)")
_YEAR_CUE = re.compile(
    r"(?:\b(?:in|since|from|to|during|of|until|through|by|before|after|jan(?:uary)?|feb(?:ruary)?"
    r"|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?"
    r"|nov(?:ember)?|dec(?:ember)?)|\bq[1-4]|\bfy)\s*$", re.IGNORECASE)
_PLURAL_AFTER = re.compile(r"\s+([a-z]+s)\b", re.IGNORECASE)
# Plural words that name a measure of a year rather than things counted.
_YEAR_MEASURES = frozenset({"sales", "revenues", "earnings", "profits", "losses", "results",
                            "numbers", "figures", "trends"})

# "a few of the users", "several times", "a few days later": no things are counted.
_NOT_THINGS = (r"(?!\s+(?:of|times|more|other|others|seconds?|minutes?|hours?|days?|weeks?|months?"
               r"|quarters?|years?)\b)")
# Vague quantities, read at their conventional value and marked inexact.
_VAGUE = (
    (re.compile(r"(?<![\w-])a\s+few\s+hundred(?![\w-])", re.IGNORECASE), 300),
    (re.compile(r"(?<![\w-])several\s+hundred(?![\w-])", re.IGNORECASE), 500),
    (re.compile(r"(?<![\w-])hundreds\s+of(?![\w-])", re.IGNORECASE), 300),
    (re.compile(r"(?<![\w-])a\s+few\s+thousand(?![\w-])", re.IGNORECASE), 3000),
    (re.compile(r"(?<![\w-])several\s+thousand(?![\w-])", re.IGNORECASE), 5000),
    (re.compile(r"(?<![\w-])thousands\s+of(?![\w-])", re.IGNORECASE), 3000),
    (re.compile(r"(?<![\w-])dozens\s+of(?![\w-])", re.IGNORECASE), 36),
    (re.compile(r"(?<![\w-])a\s+few(?![\w-])" + _NOT_THINGS, re.IGNORECASE), 3),
    (re.compile(r"(?<![\w-])several(?![\w-])" + _NOT_THINGS, re.IGNORECASE), 5),
)

# A share of a scale word: "half a million", "a quarter of a million", "three quarters of a million".
_SCALED_FRACTION = re.compile(
    r"(?<![\w-])(?:(?P<half>half\s+an?|an?\s+half)"
    r"|(?P<count>an?|one|two|three|four)\s+(?P<part>half|thirds?|quarters?|fifths?)(?:\s+of\s+an?)?)"
    r"\s+(?P<scale>" + _SCALE + r")\b", re.IGNORECASE)
# A couple, a few or several of a scale word, read as vague quantities.
_SCALED_VAGUE = re.compile(r"(?<![\w-])(?P<many>a\s+couple(?:\s+of)?|a\s+few|several)\s+(?P<scale>"
                           + _SCALE + r")\b(?!\s+of\b)", re.IGNORECASE)
_VAGUE_MULTIPLES = {"couple": 2, "few": 3, "several": 5}

# Number words that belong to an idiom rather than state a quantity.
_IDIOM_BEFORE = re.compile(r"\b(?:no|any|every|each|some|the|which|this|that)\s+$", re.IGNORECASE)
_IDIOM_AFTER = re.compile(r"\s+(?:of|another|or\s+(?:two|more|other)|by\s+one|on\s+one)\b",
                          re.IGNORECASE)
# "a hundred percent sure": a figure that intensifies an adjective.
_CERTAINTY = re.compile(r"\s*(?:(?:%|per\s?cent|pct)\s*)?"
                        r"(?:sure|certain|confident|positive|right|true|committed|honest)\b",
                        re.IGNORECASE)
_PERCENT_WORD = re.compile(r"\s*(?:per\s?cent|pct)\b", re.IGNORECASE)


#: Why a share of a scale word that is not a whole number is refused.
PARTIAL_REASON = "{value:,.2f} is not a whole number of rows"


# --- word numbers --------------------------------------------------------------

def _word_tokens(run: str) -> list[tuple[str, int, int]]:
    """The words of a number-word run with their offsets, articles and "and" included."""
    return [(m.group(0).lower(), m.start(), m.end()) for m in re.finditer(r"[a-z]+", run, re.IGNORECASE)]


def _accepts(previous: str | None, word: str) -> bool:
    """Whether ``word`` can follow ``previous`` inside one written number."""
    if previous is None or previous in ("a", "an"):
        return True
    if word in _SCALES or word == "dozen":
        return previous not in _SCALES or _SCALES.get(word, 0) > _SCALES[previous]
    if previous in _SCALES or previous == "dozen":
        return True
    return previous in _TENS and word in _UNITS and 0 < _UNITS[word] < 10


def _word_value(run: str) -> tuple[float | None, int]:
    """The value of the longest well-formed number at the start of ``run``, and its length.

    ``"one hundred and fifty"`` is 150, ``"fifteen hundred"`` 1500 and
    ``"a dozen thousand"`` 12000. Reading stops before a word that cannot
    continue the number, and a trailing "and" is not part of it.
    """
    total, current, previous, end = 0, 0, None, 0
    for word, _, stop in _word_tokens(run):
        if word == "and":
            if previous not in _SCALES:
                break
            continue
        if word in ("a", "an"):
            current, previous = 1, word
            continue
        if not _accepts(previous, word):
            break
        if word == "dozen":
            current = (current or 1) * 12
        elif word == "hundred":
            current = (current or 1) * 100
        elif word in _SCALES:
            total, current = total + (current or 1) * _SCALES[word], 0
        else:
            current += _UNITS.get(word, 0) + _TENS.get(word, 0)
        previous, end = word, stop
    if previous is None or previous in ("a", "an") or total + current > _LARGEST:
        return None, 0
    return float(total + current), end


def _figure(raw: str) -> float | None:
    """The value of digits ("3,500", "2.5") or number words ("twenty"), if it reads whole."""
    cleaned = raw.replace(",", "")
    if re.fullmatch(r"\d+(?:\.\d+)?", cleaned):
        return float(cleaned)
    value, length = _word_value(raw)
    return value if value is not None and length == len(raw.rstrip()) else None


def _digits(value: float) -> str:
    """``value`` as plain digits, with no separator or exponent."""
    return str(int(value)) if float(value).is_integer() else f"{value:.10g}"


# --- forms ---------------------------------------------------------------------

def _expr(sentence: str, span: Span, kind: NumberKind, value: float, canonical: str = "", *,
          high: float | None = None, exact: bool = True) -> NumberExpr:
    """The expression at ``span``, its canonical text kept only where it differs from the written."""
    text = sentence[span[0]:span[1]]
    return NumberExpr(text=text, span=span, kind=kind, value=value, high=high, exact=exact,
                      canonical="" if canonical == text else canonical)


def _is_idiom(sentence: str, span: Span) -> bool:
    """Whether the number words at ``span`` belong to an idiom rather than state a quantity.

    A run joined to a word by a hyphen ("two-factor", "one-to-one") or
    intensifying an adjective ("a hundred percent sure") is an idiom, and so
    is a lone "one" used as a pronoun ("no one", "one of", "the one").
    """
    before, after = sentence[:span[0]], sentence[span[1]:]
    if before.endswith("-") or after.startswith("-") or _CERTAINTY.match(after):
        return True
    if sentence[span[0]:span[1]].lower() != "one":
        return False
    return bool(_IDIOM_BEFORE.search(before) or _IDIOM_AFTER.match(after))


def _word_counts(sentence: str) -> Iterator[NumberExpr]:
    for m in _WORD_RUN.finditer(sentence):
        value, length = _word_value(m.group(0))
        span = (m.start(), m.start() + length)
        if value is None or _is_idiom(sentence, span):
            continue
        # A lone "one" or "zero" is reported but left as written.
        lone = sentence[span[0]:span[1]].lower() in ("one", "zero")
        yield _expr(sentence, span, "count", value, "" if lone else _digits(value))


def _digit_counts(sentence: str) -> Iterator[NumberExpr]:
    for m in _SUFFIXED.finditer(sentence):
        value = float(m.group(1).replace(",", "")) * _SUFFIXES[m.group(2).lower()]
        yield _expr(sentence, m.span(), "count", value, _digits(value))
    for m in _DIGITS_SCALE.finditer(sentence):
        if _PERCENT_WORD.match(sentence, m.end()):
            continue
        value = float(m.group(1).replace(",", "")) * _SCALES[m.group(2).lower()]
        yield _expr(sentence, m.span(), "count", value, _digits(value))
    for m in _PLAIN.finditer(sentence):
        written = m.group(0).replace(",", "")
        yield _expr(sentence, m.span(), "count", float(written), written)


def _vague_counts(sentence: str) -> Iterator[NumberExpr]:
    for pattern, value in _VAGUE:
        for m in pattern.finditer(sentence):
            yield _expr(sentence, m.span(), "count", float(value), str(value), exact=False)


def _scaled_counts(sentence: str) -> Iterator[NumberExpr]:
    for m in _SCALED_FRACTION.finditer(sentence):
        if m.group("half"):
            share = 0.5
        else:
            count = 1 if m.group("count").lower() in ("a", "an") else _UNITS[m.group("count").lower()]
            part = m.group("part").lower()
            if (count > 1) != (part.endswith("s") and part != "halves"):
                continue
            share = count / _DENOMINATORS[part]
        value = share * _SCALES[m.group("scale").lower()]
        if float(value).is_integer():
            yield _expr(sentence, m.span(), "count", value, _digits(value))
        else:
            yield _expr(sentence, m.span(), "partial", value, exact=False)
    for m in _SCALED_VAGUE.finditer(sentence):
        many = next(_VAGUE_MULTIPLES[w] for w in m.group("many").lower().split() if w in _VAGUE_MULTIPLES)
        value = float(many * _SCALES[m.group("scale").lower()])
        yield _expr(sentence, m.span(), "count", value, _digits(value), exact=False)


def _percents(sentence: str) -> Iterator[NumberExpr]:
    for m in _PERCENT.finditer(sentence):
        value = _figure(m.group(1))
        if value is None or _CERTAINTY.match(sentence, m.end()) or _is_idiom(sentence, m.span(1)):
            continue
        symbol = m.group(2).strip() == "%"
        canonical = m.group(0) if symbol else _digits(value) + "%"
        yield _expr(sentence, m.span(), "percent", value / 100, canonical)


def _money(sentence: str) -> Iterator[NumberExpr]:
    for m in _MONEY.finditer(sentence):
        raw = m.group(1) or m.group(4)
        unit = m.group(2) or m.group(5)
        scale = _SUFFIXES[unit.lower()] if unit else _SCALES.get((m.group(3) or "").lower(), 1)
        value = float(raw.replace(",", "")) * scale
        yield _expr(sentence, m.span(), "money", value, "$" + _digits(value))


def _share(value: float) -> str:
    return f"{value * 100:.10g}%"


def _fractions(sentence: str) -> Iterator[NumberExpr]:
    for m in _ONE_IN.finditer(sentence):
        denominator = _figure(m.group(1))
        if denominator is None or denominator < 1 or _YEAR.fullmatch(m.group(1)):
            continue
        yield _expr(sentence, m.span(), "fraction", 1 / denominator, _share(1 / denominator))
    for m in _WORD_FRACTION.finditer(sentence):
        if m.group(3):
            yield _expr(sentence, m.span(), "fraction", 0.5, _share(0.5))
            continue
        count = 1 if m.group(1).lower() in ("a", "an") else _UNITS[m.group(1).lower()]
        word = m.group(2).lower()
        plural = word.endswith("s") and word != "halves"
        if (count > 1) != plural:
            continue
        value = count / _DENOMINATORS[word]
        yield _expr(sentence, m.span(), "fraction", value, _share(value))


def _ranges(sentence: str) -> Iterator[NumberExpr]:
    for m in _RANGE.finditer(sentence):
        low_raw, high_raw = (m.group(2), m.group(3)) if m.group(1) else (m.group(4), m.group(5))
        low, high = _figure(low_raw), _figure(high_raw)
        if low is None or high is None or low >= high:
            continue
        if not m.group(1) and re.search(r"\bfrom\s+$", sentence[:m.start()], re.IGNORECASE):
            continue
        yield _expr(sentence, m.span(), "range", low, high=high)


def _years(sentence: str) -> Iterator[NumberExpr]:
    for m in _YEAR.finditer(sentence):
        if not _YEAR_CUE.search(sentence[:m.start()]):
            continue
        noun = _PLURAL_AFTER.match(sentence, m.end())
        if noun is not None and noun.group(1).lower() not in _YEAR_MEASURES:
            continue
        yield _expr(sentence, m.span(), "year", float(m.group(1)))


def _multipliers(sentence: str) -> Iterator[NumberExpr]:
    for m in _MULTIPLIER.finditer(sentence):
        yield _expr(sentence, m.span(), "multiplier", float(m.group(1)))


# Forms in order of precedence: of two candidates with the same span, the
# earlier form's reading is kept.
_FORMS: tuple[Callable[[str], Iterator[NumberExpr]], ...] = (
    _scaled_counts, _fractions, _ranges, _percents, _money, _multipliers, _years, _vague_counts,
    _digit_counts, _word_counts,
)


def find_numbers(sentence: str) -> tuple[NumberExpr, ...]:
    """Every number expression in ``sentence``, in order and without overlaps.

    Where two readings overlap, the longer is kept, and of two the same
    length, the form listed first in ``_FORMS``.
    """
    candidates = [(rank, expr) for rank, form in enumerate(_FORMS) for expr in form(sentence)]
    candidates.sort(key=lambda c: (c[1].span[0] - c[1].span[1], c[0], c[1].span[0]))
    chosen: list[NumberExpr] = []
    for _, expr in candidates:
        start, end = expr.span
        if all(end <= other.span[0] or other.span[1] <= start for other in chosen):
            chosen.append(expr)
    return tuple(sorted(chosen, key=lambda e: e.span))


def canonical_sentence(sentence: str) -> Canonical:
    """``sentence`` with every rewritten expression in canonical digits, and its origin map.

    Within a rewritten expression, the characters it shares with the
    written text as a prefix keep their own positions ("12" in "12 percent"),
    and the rest map to where the written text stops matching.
    """
    parts: list[str] = []
    origin: list[int] = []
    numbers: list[NumberExpr] = []
    last = 0
    for expr in find_numbers(sentence):
        start, end = expr.span
        parts.append(sentence[last:start])
        origin.extend(range(last, start))
        at = sum(len(p) for p in parts)
        replacement = expr.canonical or expr.text
        shared = len(os.path.commonprefix([expr.text, replacement]))
        origin.extend(start + min(i, shared) for i in range(len(replacement)))
        parts.append(replacement)
        numbers.append(replace(expr, span=(at, at + len(replacement))))
        last = end
    parts.append(sentence[last:])
    origin.extend(range(last, len(sentence) + 1))
    return Canonical(text="".join(parts), origin=tuple(origin), numbers=tuple(numbers))
