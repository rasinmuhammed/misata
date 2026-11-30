"""Report on how a plain-English sentence was interpreted.

``misata.generate`` turns a sentence into a schema. Each phrase of the sentence
either becomes a declaration that holds in the data, becomes one that is
approximated, or is not applied at all. This module holds the immutable
records that describe those outcomes and the ``SentenceResult`` that carries
them next to the generated tables.

A status is only as good as the evidence behind it, so ``measure`` recomputes
every measurable claim from the generated rows and records what they carry.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal

import pandas as pd

if TYPE_CHECKING:
    from misata.schema import OutcomeCurve, RateCurve, SchemaConfig

ClaimKind = Literal["count", "rate", "target", "attribute", "qualitative", "period", "relationship",
                    "window", "unrecognized"]
ClaimStatus = Literal["honored", "interpreted", "not_honored"]


def _frozen(value: Any) -> Any:
    """``value`` with every list, tuple, set and mapping made immutable and hashable."""
    if isinstance(value, Mapping):
        return Params(value)
    if isinstance(value, (list, tuple)):
        return tuple(_frozen(v) for v in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(_frozen(v) for v in value)
    return value


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_jsonable(v) for v in value]
    if isinstance(value, frozenset):
        return sorted((_jsonable(v) for v in value), key=repr)
    return value


class Params(Mapping[str, Any]):
    """An immutable, hashable and picklable mapping of a claim's declaration.

    Nested lists become tuples and nested mappings become ``Params``, so
    the whole value can be hashed and compared like the claim that holds it.
    """

    __slots__ = ("_data",)

    def __init__(self, items: Mapping[str, Any] | Iterable[tuple[str, Any]] = ()) -> None:
        pairs = items.items() if isinstance(items, Mapping) else items
        self._data: dict[str, Any] = {str(k): _frozen(v) for k, v in pairs}

    def __getitem__(self, key: str) -> Any:
        return self._data[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def __hash__(self) -> int:
        return hash(tuple(sorted(self._data.items())))

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Mapping):
            return self._data == dict(other.items())
        return NotImplemented

    def __repr__(self) -> str:
        return f"Params({self._data!r})"

    def __reduce__(self) -> tuple[Any, ...]:
        return (Params, (tuple(self._data.items()),))

    def __deepcopy__(self, memo: dict[int, Any]) -> Params:
        return self

    def to_dict(self) -> dict[str, Any]:
        """A JSON-serialisable copy: tuples become lists."""
        return {k: _jsonable(v) for k, v in self._data.items()}


@dataclass(frozen=True)
class Claim:
    """One phrase of the sentence and what became of it.

    ``span`` is the half-open character range of ``text`` within the sentence.
    ``declaration`` names the schema declaration the phrase produced, ``stated``
    is the value the sentence asked for and ``actual`` the value the data
    carries. ``reason`` explains a claim that was not honoured.

    ``params`` carries the declaration in structured form, which is what
    :func:`measure` reads; ``declaration`` is its rendering for people. The
    keys a producer may set are:

    ``exact_rate``
        a flat share of true rows over a boolean column's whole table;
    ``rate_points`` and ``true_value``
        a rate curve's ``(period, rate)`` anchors and the value counted;
    ``labels``
        the choice labels a categorical column is restricted to;
    ``months`` and ``value``
        an outcome curve's months (counted from its first) and the value each realises;
    ``end_month``, ``start_month`` and ``ratio``
        an end-to-start multiplier on an outcome curve;
    ``months`` and ``factor``
        a qualitative reading: the factor applied to those curve months;
    ``parent``, ``parent_key`` and ``child_key``
        a children-per-parent statement's parent table and the keys that join it to ``table``,
        with ``min`` and ``max`` for the bounds on every parent or ``mean`` for an average.
    """

    text: str
    span: tuple[int, int]
    kind: ClaimKind
    status: ClaimStatus
    declaration: str | None = None
    table: str | None = None
    column: str | None = None
    stated: float | str | None = None
    actual: float | str | None = None
    reason: str | None = None
    params: Mapping[str, Any] = field(default_factory=Params)

    def __post_init__(self) -> None:
        if not isinstance(self.params, Params):
            object.__setattr__(self, "params", Params(self.params))


@dataclass(frozen=True)
class Default:
    """A choice made without the sentence asking for it."""

    table: str
    column: str | None
    value: str


@dataclass(frozen=True)
class Interpretation:
    """Every claim and default behind one generated dataset."""

    sentence: str
    claims: tuple[Claim, ...]
    defaults: tuple[Default, ...]
    measured: bool = False

    @property
    def declared(self) -> tuple[Claim, ...]:
        """Claims that hold exactly as written."""
        return tuple(c for c in self.claims if c.status == "honored")

    @property
    def interpreted(self) -> tuple[Claim, ...]:
        """Claims applied with a reading or approximation of the phrase."""
        return tuple(c for c in self.claims if c.status == "interpreted")

    @property
    def not_honored(self) -> tuple[Claim, ...]:
        """Claims that had no effect on the data."""
        return tuple(c for c in self.claims if c.status == "not_honored")

    def located(self, claim: Claim) -> str:
        """The sentence with carets underneath the claim's span.

        Newlines and tabs are shown as single spaces so each character keeps
        one column and the carets stay aligned. A claim with an empty span
        names no position in the sentence, so it is shown without carets.
        """
        start, end = claim.span
        text = self.sentence.translate({ord("\n"): " ", ord("\t"): " ", ord("\r"): " "})
        if end <= start:
            return text
        return f"{text}\n{' ' * start}{'^' * (end - start)}"

    def summary(self) -> str:
        """A readable account of what was declared, assumed and not honoured."""
        sections = []

        applied = [*self.declared, *self.interpreted]
        if applied:
            suffix = "" if self.measured else " (not measured against rows)"
            lines = [f"Declared from the sentence{suffix}:"]
            for c in applied:
                line = f"  {c.text!r}"
                if c.declaration:
                    line += f" -> {c.declaration}"
                if c.stated is not None and c.actual is not None:
                    line += f" ({c.stated} → {c.actual})"
                lines.append(line)
            sections.append("\n".join(lines))

        if self.defaults:
            lines = ["Assumed:"]
            for d in self.defaults:
                where = f"{d.table}.{d.column}" if d.column else d.table
                lines.append(f"  {where}: {d.value}")
            sections.append("\n".join(lines))

        if self.not_honored:
            lines = ["Not honoured:"]
            for c in self.not_honored:
                located = self.located(c).replace("\n", "\n    ")
                lines.append(f"    {located}")
                lines.append(f"    {c.reason or c.kind}")
            sections.append("\n".join(lines))

        return "\n\n".join(sections)

    def to_dict(self) -> dict[str, Any]:
        """A JSON-serialisable form of the report."""
        claims = []
        for c in self.claims:
            entry = asdict(c)
            entry["span"] = list(c.span)
            entry["params"] = Params(c.params).to_dict()
            claims.append(entry)
        return {
            "sentence": self.sentence,
            "claims": claims,
            "defaults": [asdict(d) for d in self.defaults],
            "measured": self.measured,
        }

    def with_claims(self, claims: Iterable[Claim]) -> Interpretation:
        """A copy of this report with its claims replaced."""
        return replace(self, claims=tuple(claims))


class SentenceResult(dict[str, pd.DataFrame]):
    """The tables ``misata.generate`` produced, plus how the sentence was read.

    Behaves as a plain ``dict`` of table name to DataFrame. ``report`` is the
    ``Interpretation``; it is not carried into ``dict(result)``.
    """

    report: Interpretation

    def __init__(self, tables: Mapping[str, pd.DataFrame], report: Interpretation):
        super().__init__(tables)
        self.report = report

    def __str__(self) -> str:
        lines = [f"{name}: {len(df)} rows" for name, df in self.items()]
        summary = self.report.summary()
        return "\n".join(lines) + (f"\n\n{summary}" if summary else "")

    def __reduce__(self) -> tuple[Any, ...]:
        return (SentenceResult, (dict(self), self.report))

    def __copy__(self) -> SentenceResult:
        return SentenceResult(self, self.report)


# ---------------------------------------------------------------------------
# Measurement
# ---------------------------------------------------------------------------

Tables = Mapping[str, pd.DataFrame]

def measure(interpretation: Interpretation, tables: Tables,
            schema: SchemaConfig | None = None) -> Interpretation:
    """``interpretation`` with each measurable claim checked against ``tables``.

    Counts, rates, attribute labels and outcome-curve claims are recomputed
    from the rows and the measured value is stored in ``actual``. A claim the
    rows contradict becomes ``not_honored``, with the measurement in
    ``reason``; a claim that was not honoured to begin with keeps its reason
    and gains its ``actual``. Rate curves and outcome curves need ``schema``
    to know which value counts and how rows fall into periods. A qualitative
    reading stays ``interpreted`` unless the rows run against its direction
    (see ``_measure_qualitative``). Claims nothing in the rows can confirm
    (periods, unrecognised phrases, claims without a table) are returned
    unchanged. Neither the rows nor any random state is touched.
    """
    shaped = _shaped_months(interpretation.claims)
    report = interpretation.with_claims(
        _measured(c, tables, schema, shaped) for c in interpretation.claims)
    return replace(report, measured=True)


def _measured(claim: Claim, tables: Tables, schema: SchemaConfig | None,
              shaped: Mapping[tuple[str, str], frozenset[int]]) -> Claim:
    if claim.kind == "window":
        return _measure_window(claim, tables)
    measurer = _MEASURERS.get(claim.kind)
    if measurer is None or claim.table is None:
        return claim
    if claim.declaration is None and claim.kind != "count":
        return claim
    df = tables.get(claim.table)
    if df is None:
        return _refuted(claim, None, f"no {claim.table} table was generated")
    if measurer is _measure_qualitative:
        return _measure_qualitative(claim, df, schema, shaped.get((claim.table, claim.column or ""), frozenset()))
    if measurer is _measure_relationship:
        return _measure_relationship(claim, df, tables)
    return measurer(claim, df, schema)


def _confirmed(claim: Claim, actual: Any) -> Claim:
    return replace(claim, actual=actual)


def _refuted(claim: Claim, actual: Any, reason: str) -> Claim:
    if claim.status == "not_honored":
        return replace(claim, actual=actual)
    return replace(claim, status="not_honored", actual=actual, reason=reason)


def _measure_count(claim: Claim, df: pd.DataFrame, schema: SchemaConfig | None) -> Claim:
    n = len(df)
    if claim.stated is not None and n == int(float(claim.stated)):
        return _confirmed(claim, n)
    return _refuted(claim, n, f"the {claim.table} table has {n} rows")


# A rate is checked as whole rows: over ``rows`` rows, ``rate`` asks for
# exactly round_half_up(rate × rows) of them to carry the counted value.
@dataclass(frozen=True)
class _RateCheck:
    label: str
    rate: float
    hits: int
    rows: int

    @property
    def expected(self) -> int:
        # The generator's own rounding, so a check can never disagree with it by arithmetic.
        from misata.simulator import round_half_up

        return round_half_up(self.rate * self.rows)

    def holds(self) -> bool:
        return self.hits == self.expected

    def describe(self, where: str) -> str:
        scope = "" if self.label == "all" else f" in {self.label}"
        return (f"{self.hits} of {self.rows} rows{scope} carry the counted value of {where}, "
                f"where {self.rate:g} of {self.rows} rows is {self.expected}")


def _measure_rate(claim: Claim, df: pd.DataFrame, schema: SchemaConfig | None) -> Claim:
    if claim.column not in df.columns or claim.declaration is None:
        return _refuted(claim, None, f"the {claim.table} table has no {claim.column} column")
    exact = _measure_exact_rate(claim, df, schema)
    return exact if exact is not None else _measure_rate_curve(claim, df, schema)


def _measure_exact_rate(claim: Claim, df: pd.DataFrame,
                        schema: SchemaConfig | None) -> Claim | None:
    """A flat rate on a boolean column: the share of true rows over the whole table."""
    if "exact_rate" not in claim.params:
        return None
    rate = float(claim.params["exact_rate"])
    check = _RateCheck("all", rate, int(df[claim.column].eq(True).sum()), len(df))
    share = check.hits / check.rows if check.rows else None
    # "20% inactive" declares 80% true rows; report the share the sentence named.
    if share is not None and _states_complement(claim, rate):
        share = 1.0 - share
    return _judged(claim, [check], share)


def _states_complement(claim: Claim, rate: float) -> bool:
    if not isinstance(claim.stated, (int, float)):
        return False
    return abs(float(claim.stated) - (1.0 - rate)) < abs(float(claim.stated) - rate)


def _measure_rate_curve(claim: Claim, df: pd.DataFrame, schema: SchemaConfig | None) -> Claim:
    """A rate curve, checked in every period of the claim the rows can be placed in.

    When no anchor can be placed (a running period index, no time column, no
    rows in the period) nothing was measured, so the claim is returned unchanged.
    """
    curve = _curve_for(claim, schema)
    if curve is None:
        return claim
    hit = df[claim.column] == curve.true_value
    periods = _period_labels(df, curve)
    checks = [c for p in curve.rate_points or [] for c in _period_checks(p, hit, periods)]
    if not checks:
        return claim
    share: float | None = float(hit.mean()) if len(df) else None
    # One rate stated over several periods ("20% in Q3") is reported over all of them.
    if len({c.rate for c in checks}) == 1:
        share = sum(c.hits for c in checks) / sum(c.rows for c in checks)
    return _judged(claim, checks, share)


def _curve_for(claim: Claim, schema: SchemaConfig | None) -> RateCurve | None:
    """The schema's rate curve the claim declares: same column, value and anchors."""
    points = claim.params.get("rate_points")
    if points is None or schema is None:
        return None
    for curve in schema.rate_curves or []:
        anchors = tuple((str(p["period"]), float(p["rate"])) for p in curve.rate_points or [])
        if ((curve.table, curve.column) == (claim.table, claim.column) and anchors == tuple(points)
                and curve.true_value == claim.params.get("true_value")):
            return curve
    return None


def _period_labels(df: pd.DataFrame, curve: RateCurve) -> pd.Series | None:
    """Each row's period as ``2024-01`` or ``2024Q1``, or None when rows carry no time."""
    if curve.time_column not in df.columns:
        return None
    stamps = pd.to_datetime(df[curve.time_column], errors="coerce")
    if stamps.isna().all():
        return None
    return stamps.dt.to_period("Q" if curve.time_unit == "quarter" else "M").astype(str)


def _period_checks(point: Mapping[str, Any], hit: pd.Series,
                   periods: pd.Series | None) -> list[_RateCheck]:
    """The rows of each period an anchor covers; none when the anchor cannot be placed.

    An anchor dated ``2024-07`` or ``2024-Q3`` covers that period. A bare
    calendar month (``7``) recurs, so it covers July of every year the rows
    reach, each July checked on its own as the generator enforces it.
    """
    label, rate = str(point.get("period", "")), point.get("rate")
    if rate is None:
        return []
    if label == "all":
        return [_RateCheck(label, float(rate), int(hit.sum()), len(hit))]
    if periods is None:
        return []
    if re.fullmatch(r"\d{4}-(\d{2}|Q[1-4])", label):
        dated = [label.replace("-Q", "Q")]
    elif label.isdigit() and 1 <= int(label) <= 12:
        dated = sorted(p for p in pd.unique(periods) if re.fullmatch(rf"\d{{4}}-{int(label):02d}", str(p)))
    else:
        return []
    checks = []
    for period in dated:
        mask = periods == period
        if mask.any():
            checks.append(_RateCheck(str(period), float(rate), int(hit[mask].sum()), int(mask.sum())))
    return checks


def _judged(claim: Claim, checks: list[_RateCheck], share: float | None) -> Claim:
    failed = [c for c in checks if not c.holds()]
    if not failed:
        return _confirmed(claim, share)
    where = f"{claim.table}.{claim.column}"
    return _refuted(claim, share, "; ".join(c.describe(where) for c in failed))


def _measure_attribute(claim: Claim, df: pd.DataFrame, schema: SchemaConfig | None) -> Claim:
    """Every non-null value of the column is one of the labels the declaration names.

    A null carries no label, so it neither confirms nor contradicts the claim;
    a column with no value at all cannot carry the label and is refuted.
    """
    labels = claim.params.get("labels")
    if labels is None:
        return claim
    if claim.column not in df.columns:
        return _refuted(claim, None, f"the {claim.table} table has no {claim.column} column")
    named = {_label_key(label) for label in labels}
    values = df[claim.column].dropna()
    if values.empty:
        return _refuted(claim, None, f"no row of {claim.table}.{claim.column} carries the label")
    seen = [_label_text(v) for v in pd.unique(values)]
    actual = seen[0] if len(seen) == 1 else "{" + ", ".join(seen) + "}"
    outside = [v for v in seen if _label_key(v) not in named]
    if not outside:
        return _confirmed(claim, actual)
    stray = int((~values.map(lambda v: _label_key(v) in named)).sum())
    shown = ", ".join(repr(v) for v in outside[:3]) + (", ..." if len(outside) > 3 else "")
    return _refuted(claim, actual, f"{stray} of {len(values)} non-null rows of "
                                   f"{claim.table}.{claim.column} hold {shown}, outside the named labels")


def _label_text(value: Any) -> str:
    """``value`` as a sentence would write it; a whole-number float drops its ``.0``."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _label_key(value: Any) -> str:
    """The form labels are compared in, as the attribute binder reads them."""
    from misata.story_attributes import normalise

    text = _label_text(value)
    try:
        number = float(text)
    except ValueError:
        return normalise(text)
    return normalise(_label_text(number)) if math.isfinite(number) else normalise(text)


# ---------------------------------------------------------------------------
# Outcome curves
# ---------------------------------------------------------------------------
#
# Curve claims name the curve's months, counted from the curve's first month,
# in their params. The calendar window of each month is the one the
# generator filled, resolved from the schema's curve, and a month's realised
# value is its rows' sum of the curve's column (its row count for a curve of
# counts), the same aggregate the generator targets.

#: How far a month's realised total may sit from its stated value: one cent.
TARGET_TOLERANCE = 0.01
#: How far, relative to the stated ratio, an end-to-start ratio may sit from it.
RATIO_TOLERANCE = 1e-6


def plain_number(value: float) -> str:
    """``value`` with at most two decimals and no trailing zeros: ``50000``, ``1.15``."""
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def months_label(months: Sequence[int]) -> str:
    """``month 3`` for one month, ``months 10-12`` for a run of them."""
    if len(months) == 1:
        return f"month {months[0]}"
    return f"months {months[0]}-{months[-1]}"


def _outcome_curve(claim: Claim, schema: SchemaConfig | None) -> OutcomeCurve | None:
    if schema is None:
        return None
    for curve in schema.outcome_curves or []:
        if (curve.table, curve.column) == (claim.table, claim.column) and curve.time_unit == "month":
            return curve
    return None


def _curve_totals(claim: Claim, df: pd.DataFrame,
                  schema: SchemaConfig | None) -> tuple[OutcomeCurve, dict[int, float]] | None:
    """The claim's curve and each of its months' realised total, keyed by curve month."""
    from misata.engines import FactEngine

    curve = _outcome_curve(claim, schema)
    if curve is None or schema is None or curve.time_column not in df.columns:
        return None
    counts = curve.value_mode == "count"
    if not counts and curve.column not in df.columns:
        return None
    values = pd.Series(1.0, index=df.index) if counts else pd.to_numeric(df[curve.column], errors="coerce")
    stamps = pd.to_datetime(df[curve.time_column], errors="coerce")
    totals: dict[int, float] = {}
    for position, bucket in enumerate(FactEngine().period_buckets(curve, schema.get_columns(curve.table)), 1):
        month = int(bucket.label[len("month:"):]) if bucket.label.startswith("month:") else position
        totals[month] = float(values[(stamps >= bucket.start) & (stamps < bucket.end)].sum())
    return curve, totals


def _missing_month(claim: Claim, months: Iterable[int], totals: Mapping[int, float]) -> Claim | None:
    for month in months:
        if month not in totals:
            return _refuted(claim, None, f"the {claim.table}.{claim.column} curve has no month {month}")
    return None


def _measure_target(claim: Claim, df: pd.DataFrame, schema: SchemaConfig | None) -> Claim:
    """A stated month value, or an end-to-start multiplier, checked on the curve's months.

    A stated value holds when every month it names realises it within
    ``TARGET_TOLERANCE``. A multiplier holds when the realised ratio of its
    end month to its start month is within ``RATIO_TOLERANCE`` of it, which an
    exact-target curve guarantees by construction; on a curve that only
    shapes its periods the ratio is approximate, so the claim is interpreted.
    """
    measured = _curve_totals(claim, df, schema)
    if measured is None or claim.stated is None or isinstance(claim.stated, str):
        return claim
    curve, totals = measured
    params = claim.params
    if "ratio" in params:
        return _measure_ratio(claim, curve, totals, int(params["end_month"]), int(params["start_month"]))
    if "months" not in params or "value" not in params:
        return claim
    months = [int(m) for m in params["months"]]
    missing = _missing_month(claim, months, totals)
    if missing is not None:
        return missing
    stated = float(params["value"])
    realised = [round(totals[m], 2) for m in months]
    actual: float | str = realised[0] if len(set(realised)) == 1 else ", ".join(map(plain_number, realised))
    off = [m for m in months if abs(totals[m] - stated) > TARGET_TOLERANCE]
    if not off:
        return _confirmed(claim, actual)
    return _refuted(claim, actual, f"curve month {off[0]} of {claim.table}.{claim.column} totals "
                                   f"{plain_number(totals[off[0]])}, not {plain_number(stated)}")


def _measure_ratio(claim: Claim, curve: OutcomeCurve, totals: Mapping[int, float],
                   end: int, start: int) -> Claim:
    from misata.engines import FactEngine

    missing = _missing_month(claim, (start, end), totals)
    if missing is not None:
        return missing
    where = f"{claim.table}.{claim.column}"
    if totals[start] == 0:
        return _refuted(claim, None, f"curve month {start} of {where} totals 0, so no ratio to it exists")
    exact = totals[end] / totals[start]
    # Reported to nine decimals, so float noise does not show; judged unrounded.
    ratio = round(exact, 9)
    stated = float(claim.params["ratio"])
    if not FactEngine.curve_has_exact_targets(curve):
        if claim.status == "not_honored":
            return replace(claim, actual=ratio)
        return replace(claim, status="interpreted", actual=ratio,
                       reason=f"the {where} curve shapes its months approximately, so month {end} / "
                              f"month {start} realises {ratio:.6g} rather than exactly {stated:g}")
    if abs(exact - stated) <= RATIO_TOLERANCE * abs(stated):
        return _confirmed(claim, ratio)
    return _refuted(claim, ratio, f"curve month {end} / month {start} of {where} is {ratio:.6g}, not {stated:g}")


def _shaped_months(claims: Iterable[Claim]) -> dict[tuple[str, str], frozenset[int]]:
    """The curve months each curve's qualitative readings move away from its baseline."""
    shaped: dict[tuple[str, str], set[int]] = {}
    for claim in claims:
        factor, months = claim.params.get("factor"), claim.params.get("months")
        if claim.kind == "qualitative" and factor is not None and months and float(factor) != 1.0:
            shaped.setdefault((claim.table or "", claim.column or ""), set()).update(int(m) for m in months)
    return {key: frozenset(months) for key, months in shaped.items()}


def _comparison_months(months: Sequence[int], totals: Mapping[int, float],
                       shaped: frozenset[int]) -> list[int] | None:
    """The nearest run of as many curve months, before ``months`` or else after, that no reading shapes."""
    width = len(months)
    first, last = min(totals), max(totals)
    before = [months[0] - k * width for k in range(1, (months[0] - first) // width + 1)]
    after = [months[0] + k * width for k in range(1, (last - months[-1]) // width + 1)]
    for start in before + after:
        window = list(range(start, start + width))
        if all(m in totals and m not in shaped for m in window):
            return window
    return None


def _measure_qualitative(claim: Claim, df: pd.DataFrame, schema: SchemaConfig | None,
                         shaped: frozenset[int]) -> Claim:
    """A qualitative reading, kept ``interpreted`` unless the rows run against its direction.

    The declaration names a run of curve months and the factor the word was
    read as. ``actual`` is the run's realised total. The direction is judged
    against the comparison period: the nearest run of as many months, earlier
    if the curve has one and otherwise later, that no reading of this
    sentence with a factor other than 1 shapes. A factor above 1 claims the
    run's total exceeds the comparison period's by more than
    ``TARGET_TOLERANCE``, a factor below 1 that it falls short of it by more
    than that, and a factor of exactly 1 ("flat") claims no direction. A
    reading the comparison contradicts is ``not_honored``; with no comparison
    period available the direction is not judged.
    """
    factor_param, months_param = claim.params.get("factor"), claim.params.get("months")
    measured = _curve_totals(claim, df, schema) if factor_param is not None and months_param else None
    if factor_param is None or not months_param or measured is None:
        return claim
    _, totals = measured
    months = [int(m) for m in months_param]
    missing = _missing_month(claim, months, totals)
    if missing is not None:
        return missing
    total = sum(totals[m] for m in months)
    factor = float(factor_param)
    comparison = _comparison_months(months, totals, shaped) if factor != 1.0 else None
    if comparison is None:
        return _confirmed(claim, round(total, 2))
    baseline = sum(totals[m] for m in comparison)
    margin = total - baseline if factor > 1.0 else baseline - total
    if margin > TARGET_TOLERANCE:
        return _confirmed(claim, round(total, 2))
    side = "above" if factor > 1.0 else "below"
    return _refuted(claim, round(total, 2),
                    f"curve {months_label(months)} of {claim.table}.{claim.column} total {plain_number(total)}, "
                    f"not {side} the {plain_number(baseline)} of curve {months_label(comparison)}, "
                    f"which no other phrase shapes")


def _measure_relationship(claim: Claim, children: pd.DataFrame, tables: Tables) -> Claim:
    """Children per parent, counted on the rows, a parent with no children counting 0.

    Bounds hold when every parent's count lies within them. A mean holds
    when the child rows divided by the parent rows equal it; an interpreted
    mean gains the measured figure and keeps its status.
    """
    params = claim.params
    parent, key, fk = params["parent"], params["parent_key"], params["child_key"]
    parents = tables.get(parent)
    if parents is None or key not in parents.columns or fk not in children.columns:
        return _refuted(claim, None, f"no {parent}.{key} and {claim.table}.{fk} to count children by")
    if "mean" in params:
        share = round(len(children) / len(parents), 4) if len(parents) else 0.0
        if claim.status == "honored" and share != float(params["mean"]):
            return _refuted(claim, share, f"{len(children)} {claim.table} rows give {share:g} "
                                          f"per {parent} row, not {float(params['mean']):g}")
        return _confirmed(claim, share)
    counts = children[fk].value_counts().reindex(parents[key], fill_value=0)
    low, high = (int(counts.min()), int(counts.max())) if len(counts) else (0, 0)
    observed = f"{low} to {high}"
    if low < int(params["min"]) or high > int(params["max"]):
        return _refuted(claim, observed, f"{parent} rows hold {low} to {high} {claim.table} rows "
                                         f"each, outside {params['min']} to {params['max']}")
    return _confirmed(claim, observed)


def _measure_window(claim: Claim, tables: Tables) -> Claim:
    """Every date a window bounds lies within it; ``actual`` is the earliest and latest found."""
    if claim.status == "not_honored" or "columns" not in claim.params:
        return claim
    start = pd.Timestamp(claim.params["start"])
    end = pd.Timestamp(claim.params["end"]) + pd.Timedelta(days=1) - pd.Timedelta(seconds=1)
    low: pd.Timestamp | None = None
    high: pd.Timestamp | None = None
    outside = []
    for name in claim.params["columns"]:
        table, _, column = str(name).partition(".")
        df = tables.get(table)
        if df is None or column not in df.columns:
            continue
        values = pd.to_datetime(df[column], errors="coerce").dropna()
        if values.empty:
            continue
        first, last = values.min(), values.max()
        low, high = min(first, low or first), max(last, high or last)
        if first < start or last > end:
            outside.append(f"{name} runs {first} to {last}")
    actual = f"{low}..{high}" if low is not None else None
    if outside:
        return _refuted(claim, actual, f"dates outside {claim.params['start']}..{claim.params['end']}: "
                                       + "; ".join(outside))
    return _confirmed(claim, actual)


# A qualitative reading also needs the months the sentence's other readings
# shape, and a relationship its parent table, so ``_measured`` passes them.
_MEASURERS: dict[str, Callable[..., Claim]] = {
    "count": _measure_count,
    "rate": _measure_rate,
    "attribute": _measure_attribute,
    "target": _measure_target,
    "qualitative": _measure_qualitative,
    "relationship": _measure_relationship,
}
