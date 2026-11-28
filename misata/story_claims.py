"""The ledger of claims a sentence makes and what the parser did with each.

Every extractor in the sentence parser records the span of text it consumed
as a :class:`~misata.interpretation.Claim`. Once all of them have run, any
number in the sentence that no claim covers is recorded as ``unrecognized``,
so a figure the parser could not use is reported rather than dropped.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, List, Optional, Tuple

from misata.interpretation import Claim

if TYPE_CHECKING:
    from misata.schema import SchemaConfig
    from misata.spec_prompt import SpecReport

Span = Tuple[int, int]

#: A figure as people write it in a sentence: ``500``, ``1,000``, ``2.5%``,
#: ``12 %``, ``5k``, ``1.5M``, ``$50k``, ``10x``, or a calendar period
#: written as ``2024-01``, ``2024-01-15`` or ``2024/01/15``. Digits inside a
#: word (``Q3``, ``B2B``, ``3rd``) are labels, not figures, and do not match.
NUMBER_TOKEN = re.compile(
    r"(?<![\w.$])(?:"
    r"\d{4}([-/])(?:0?[1-9]|1[0-2])(?:\1(?:0?[1-9]|[12]\d|3[01]))?(?![\d/-])"
    r"|\$?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:\s?%|[kmb](?![a-z])|x(?![a-z]))?"
    r")(?![\w%])",
    re.IGNORECASE,
)

#: Why a figure no extractor consumed is reported.
UNRECOGNISED_REASON = "the parser could not turn it into a declaration, so it had no effect on the data"

# A clause ends at a comma, semicolon or full stop that is not part of a
# number, at a line break, or at the word "and".
_CLAUSE_END = re.compile(r"[,;](?!\d)|\.(?!\d)|\n|\band\b", re.IGNORECASE)


class ClaimLedger:
    """The claims recorded while parsing one sentence.

    The first claim recorded for a span is kept; a later claim for exactly
    the same span is ignored, so extractors that read the same words do not
    report them twice. Claims with an empty span name no position and are
    all kept.
    """

    def __init__(self) -> None:
        self._claims: List[Claim] = []

    def record(self, claim: Claim) -> None:
        """Add ``claim`` unless a claim for the same span is already recorded."""
        located = claim.span[1] > claim.span[0]
        if located and any(c.span == claim.span for c in self._claims):
            return
        self._claims.append(claim)

    def relocate(self, sentence: str, origin: list[int]) -> None:
        """Move every claim's span onto ``sentence`` through ``origin`` and retake its text.

        ``origin`` maps positions of the sentence the claims were recorded
        against to positions of ``sentence`` (see :func:`with_percent_signs`).
        """
        from dataclasses import replace

        moved = []
        for claim in self._claims:
            start, end = claim.span
            if end <= start:
                moved.append(claim)
                continue
            span = (origin[start], origin[end])
            moved.append(replace(claim, span=span, text=sentence[span[0]:span[1]]))
        self._claims = moved

    def claims(self) -> Tuple[Claim, ...]:
        """Every recorded claim, in sentence order."""
        return tuple(sorted(self._claims, key=lambda c: c.span))

    def covers(self, span: Span) -> bool:
        """Whether a recorded claim contains all of ``span``."""
        start, end = span
        return any(c.span[0] <= start and end <= c.span[1] for c in self._claims
                   if c.span[1] > c.span[0])

    def overlaps(self, span: Span) -> bool:
        """Whether a recorded claim shares any character with ``span``."""
        start, end = span
        return any(c.span[0] < end and start < c.span[1] for c in self._claims)

    def next_claim_start(self, position: int) -> Optional[int]:
        """Where the first recorded claim after ``position`` begins."""
        starts = [c.span[0] for c in self._claims if c.span[0] > position]
        return min(starts) if starts else None

    def uncovered_numbers(self, sentence: str) -> List[Tuple[str, Span]]:
        """Figures in ``sentence`` that no recorded claim contains."""
        return [(m.group(0), m.span()) for m in NUMBER_TOKEN.finditer(sentence)
                if not self.covers(m.span())]


# "12 percent", "12 per cent" and "12 pct" are written "12%" before parsing.
_PERCENT_WORD = re.compile(r"(?<=\d)\s*(?:per\s?cent|pct)\b", re.IGNORECASE)


def with_percent_signs(sentence: str) -> tuple[str, list[int]]:
    """``sentence`` with each percent word written as ``%``, and where each position came from.

    The second value maps every position of the rewritten sentence, and its
    end, to the position in ``sentence`` it stands for. The ``%`` maps to the
    start of the word it replaced and the position after it to the word's
    end, so a span ending at the ``%`` ends after the word.
    """
    parts: list[str] = []
    origin: list[int] = []
    last = 0
    for match in _PERCENT_WORD.finditer(sentence):
        parts.append(sentence[last:match.start()])
        origin.extend(range(last, match.start()))
        parts.append("%")
        origin.append(match.start())
        last = match.end()
    parts.append(sentence[last:])
    origin.extend(range(last, len(sentence) + 1))
    return "".join(parts), origin


def clause_span(sentence: str, start: int, end: int, ledger: ClaimLedger) -> Span:
    """Extend ``start:end`` to the end of its clause.

    The clause stops at the first clause boundary after ``end`` or where the
    next recorded claim begins, whichever is earlier, and never takes
    trailing whitespace.
    """
    boundary = _CLAUSE_END.search(sentence, end)
    stop = boundary.start() if boundary else len(sentence)
    next_claim = ledger.next_claim_start(start)
    if next_claim is not None:
        stop = min(stop, next_claim)
    stop = max(stop, end)
    while stop > end and sentence[stop - 1].isspace():
        stop -= 1
    return start, stop


def clause_bounds(sentence: str, start: int, end: int) -> Span:
    """The clause containing ``start:end``, between the nearest clause boundaries."""
    clause_start = 0
    for boundary in _CLAUSE_END.finditer(sentence, 0, start):
        clause_start = boundary.end()
    after = _CLAUSE_END.search(sentence, end)
    return clause_start, after.start() if after else len(sentence)


def record_unrecognised_numbers(sentence: str, ledger: ClaimLedger) -> None:
    """Record every figure no claim covers as an ``unrecognized`` claim.

    Each claim runs from the figure to the end of its clause, so a second
    figure in the same clause is reported with the first rather than alone.
    """
    for match in NUMBER_TOKEN.finditer(sentence):
        if ledger.covers(match.span()):
            continue
        start, end = clause_span(sentence, match.start(), match.end(), ledger)
        ledger.record(Claim(text=sentence[start:end], span=(start, end), kind="unrecognized",
                            status="not_honored", reason=UNRECOGNISED_REASON))


def locate(sentence: str, phrase: str) -> Optional[Span]:
    """The span of ``phrase`` in ``sentence``, ignoring case and spacing."""
    words = phrase.split()
    if not words:
        return None
    pattern = r"(?<!\w)" + r"\s+".join(re.escape(w) for w in words) + r"(?!\w)"
    match = re.search(pattern, sentence, re.IGNORECASE)
    return match.span() if match else None


def lowered(sentence: str) -> str:
    """``sentence`` in lower case, with every character keeping its offset.

    ``str.lower`` turns a few characters into two (``İ`` becomes ``i̇``),
    which would shift the span of every match after them. Those characters
    are left as they are.
    """
    return "".join(ch.lower() if len(ch.lower()) == 1 else ch for ch in sentence)


def spec_claims(text: str, schema: "SchemaConfig", report: "SpecReport") -> List[Claim]:
    """Claims for a structured spec: its stated row counts and untranslated rules.

    A stated row count is honoured when the table was built with that many
    rows. A rule the spec parser left untranslated is reported as written by
    that parser; it names no position in the text, so its span is empty.
    """
    from misata.spec_prompt import stated_row_counts

    rows = {t.name: t.row_count for t in schema.tables}
    claims: List[Claim] = []
    for table, count, span in stated_row_counts(text):
        honored = rows.get(table) == count
        claims.append(Claim(
            text=text[span[0]:span[1]], span=span, kind="count",
            status="honored" if honored else "not_honored",
            declaration=f"{table}.row_count = {count}" if honored else None,
            table=table, stated=count,
            reason=None if honored else f"no table {table!r} with {count} rows was built",
        ))
    for rule in report.untranslated:
        claims.append(Claim(text=rule, span=(0, 0), kind="unrecognized", status="not_honored",
                            reason="the spec parser did not translate this rule"))
    return claims
