"""The claims behind a monthly outcome curve built from a sentence.

A curve the sentence parser builds is numbered in curve months, month 1 being
the curve's first. Stated values ("$50k in January"), multipliers
("doubled") and qualitative words ("strong Q4") each become a claim whose
declaration names the curve months it constrains, so the rows can be measured
against it (see :func:`misata.interpretation.measure`).

The parser reads a calendar month or quarter as the curve month of the same
number. That holds while the curve starts in January; a curve that starts in
another month would place the phrase in a different calendar month, so the
claim is refused with the curve's start in its reason.
"""

from __future__ import annotations

import calendar
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Dict, List, NamedTuple, Optional, Sequence, Tuple

from misata.interpretation import Claim, ClaimKind, ClaimStatus, months_label, plain_number

if TYPE_CHECKING:
    from misata.schema import OutcomeCurve, SchemaConfig

Span = Tuple[int, int]


class CurveAnchor(NamedTuple):
    """A stated value for one curve month and the words that stated it."""

    value: float
    span: Span
    #: Whether the words named a calendar month or quarter, not a curve month.
    calendar: bool


class CurveReading(NamedTuple):
    """A qualitative word read as a factor on a run of calendar months."""

    span: Span
    factor: float
    months: Tuple[int, ...]
    #: The period as the sentence named it: ``March``, ``Q4``, ``July-August``.
    label: str


class CurveMultiplier(NamedTuple):
    """An overall growth multiplier and the curve months it relates."""

    factor: float
    span: Span
    start: int
    end: int


def month_name(month: int) -> str:
    """``March`` for 3."""
    return calendar.month_name[month]


def months_period(months: Sequence[int]) -> str:
    """``November`` for one month, ``July-August`` for a run."""
    if len(months) == 1:
        return month_name(months[0])
    return f"{month_name(months[0])}-{month_name(months[-1])}"


class CurveShape(NamedTuple):
    """Everything a sentence contributed to one monthly curve, and what was applied."""

    anchors: Dict[int, CurveAnchor]
    readings: Sequence[CurveReading]
    multiplier: Optional[CurveMultiplier]
    multiplier_applied: bool
    #: The factor finally applied to each month, after later phrases replaced earlier ones.
    applied: Dict[int, float]
    #: Each month pinned to an exact value, with the phrase that pinned it and the value.
    pinned: Dict[int, Tuple[str, float]]


#: Why a reading of "flat" is not a level period.
FLAT_REASON = "read as following the curve's trend; not held level"


def curve_claims(story: str, where: Tuple[str, str], shape: CurveShape,
                 quote: Optional[Callable[[Span], str]] = None) -> List[Claim]:
    """The target, multiplier and qualitative claims behind the curve on ``where``.

    ``quote`` gives the words a reason quotes for a span of ``story``; by
    default they are ``story``'s own.

    Stated values are pinned exactly, so they are honoured until measured.
    Qualitative words are applied as a factor the parser chose, so they are
    interpreted, unless a later phrase replaced that factor in one of their
    months. A multiplier is refused when two or more stated values already
    fix the curve.
    """
    table, column = where
    prefix = f"{table}.{column}"

    def claim(span: Span, kind: ClaimKind, status: ClaimStatus, declaration: Optional[str],
              stated: Optional[float], reason: Optional[str] = None,
              params: dict[str, Any] | None = None) -> Claim:
        return Claim(text=story[span[0]:span[1]], span=span, kind=kind, status=status,
                     declaration=declaration, table=table, column=column, stated=stated, reason=reason,
                     params=params or {})

    claims = []
    by_span: Dict[Span, List[int]] = {}
    for month, anchor in sorted(shape.anchors.items()):
        by_span.setdefault(anchor.span, []).append(month)
    for span, months in by_span.items():
        value = shape.anchors[months[0]].value
        each = " each" if len(months) > 1 else ""
        declaration = f"{prefix} curve {months_label(months)} = {plain_number(value)}{each}"
        claims.append(claim(span, "target", "honored", declaration, value,
                            params={"months": tuple(months), "value": value}))
    for reading in shape.readings:
        of = "trend" if reading.factor == 1.0 else "baseline"
        declaration = f"{prefix} {reading.label} × {reading.factor:g} of {of} (curve {months_label(reading.months)})"
        params = {"months": tuple(reading.months), "factor": reading.factor}
        replaced = _replacement(quote or (lambda span: story[span[0]:span[1]]), reading, shape)
        if replaced is not None:
            claims.append(claim(reading.span, "qualitative", "not_honored", declaration, reading.factor, replaced,
                                params))
        else:
            reason = FLAT_REASON if reading.factor == 1.0 else None
            claims.append(claim(reading.span, "qualitative", "interpreted", declaration, reading.factor, reason,
                                params))
    multiplier = shape.multiplier
    if multiplier is not None:
        if shape.multiplier_applied:
            declaration = f"{prefix} curve month {multiplier.end} / month {multiplier.start} = {multiplier.factor:g}"
            claims.append(claim(multiplier.span, "target", "honored", declaration, multiplier.factor,
                                params={"end_month": multiplier.end, "start_month": multiplier.start,
                                        "ratio": multiplier.factor}))
        else:
            claims.append(claim(multiplier.span, "target", "not_honored", None, multiplier.factor,
                                "two or more stated values already fix the curve, so the multiplier "
                                "was not applied"))
    return claims


def _replacement(quote: Callable[[Span], str], reading: CurveReading, shape: CurveShape) -> Optional[str]:
    """Why ``reading``'s factor is not the one its months carry, or None when it is.

    A month pinned to a stated value ignores every factor. Otherwise the
    month carries the factor of the last phrase applied to it, which for a
    named event is the stronger of its own and the one before it.
    """
    for month in reading.months:
        if month in shape.pinned:
            text, value = shape.pinned[month]
            return f"replaced by {text!r}, which pins curve month {month} to {plain_number(value)}"
        applied = shape.applied.get(month, reading.factor)
        if applied == reading.factor:
            continue
        setters = [r for r in shape.readings if month in r.months and r.factor == applied]
        by = quote(setters[-1].span) if setters else "another phrase"
        return f"replaced by {by!r}, which sets {month_name(month)} ×{applied:g}"
    return None


def calendar_shift(curve: "OutcomeCurve", schema: "SchemaConfig") -> Optional[str]:
    """Why calendar months read as curve months land elsewhere, or None when they align.

    The curve's months are counted from its start, which the generator takes
    from the curve or from its time column, so they match calendar months of
    the same number only when that start is in January.
    """
    from misata.engines import FactEngine

    buckets = FactEngine().period_buckets(curve, schema.get_columns(curve.table))
    if not buckets or buckets[0].start.month == 1:
        return None
    start = buckets[0].start
    later = start.month - 1
    return (f"the {curve.table}.{curve.column} curve starts in {start:%B %Y}, so each calendar month the "
            f"sentence names falls {later} month{'s' if later > 1 else ''} later in the rows")


def aligned(claims: Sequence[Claim], calendar_spans: Sequence[Span], schema: "SchemaConfig") -> List[Claim]:
    """``claims``, with those naming calendar periods refused when their curve's months do not align."""
    from dataclasses import replace

    shifts = {(c.table, c.column): calendar_shift(c, schema) for c in schema.outcome_curves or []}
    out = []
    for claim in claims:
        shift = shifts.get((claim.table or "", claim.column or "")) if claim.span in calendar_spans else None
        if shift is not None and claim.status != "not_honored":
            claim = replace(claim, status="not_honored", reason=shift)
        out.append(claim)
    return out


__all__ = ["FLAT_REASON", "CurveAnchor", "CurveMultiplier", "CurveReading", "CurveShape", "aligned", "calendar_shift",
           "curve_claims", "month_name", "months_period"]
