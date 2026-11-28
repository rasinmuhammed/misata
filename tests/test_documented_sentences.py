"""Every sentence the documentation shows is honoured as written.

The registry in ``story_examples`` holds what each documented sentence's own
words state. Each sentence is generated the way its page runs it (its
``rows``, and its seed or 42), and the report and the rows are held to those
statements: nothing reported as not honoured, every stated count and rate
exact, every named label the only one present, every stated direction true
of the outcome curve's period totals.
"""

from __future__ import annotations

import calendar
import operator
import warnings

import pandas as pd
import pytest
from story_examples import EXAMPLES, DocumentedCall, Expect, documented_calls, documented_sentences

import misata
from misata.simulator import round_half_up

_COMPARE = {">": operator.gt, "<": operator.lt, ">=": operator.ge, "<=": operator.le}
_MONTHS = {name.lower(): i for i, name in enumerate(calendar.month_abbr) if name}


def _runs() -> list[DocumentedCall]:
    """Each distinct way the documentation runs a registered sentence, in page order."""
    seen: dict[tuple, DocumentedCall] = {}
    for call in documented_calls():
        seed = call.seed if call.seed is not None else 42
        seen.setdefault((call.sentence, call.rows, seed, call.options),
                        DocumentedCall(call.sentence, call.path, call.rows, seed, call.options))
    return list(seen.values())


def _run_id(call: DocumentedCall) -> str:
    rows = "" if call.rows is None else f"-rows{call.rows}"
    options = "".join(f"-{key}" for key, _ in call.options)
    return f"{call.sentence[:60]}{rows}-seed{call.seed}{options}"


def test_every_documented_sentence_is_registered():
    cited = documented_sentences()
    missing = {s: files for s, files in cited.items() if s not in EXAMPLES}
    assert not missing, "documented sentences with no registry entry:\n" + "\n".join(
        f"  {s!r}  ({', '.join(files)})" for s, files in missing.items())


def test_every_registered_sentence_is_documented():
    stale = sorted(set(EXAMPLES) - set(documented_sentences()))
    assert not stale, f"registry entries no page shows: {stale}"


def _in_period(stamp: pd.Timestamp, label: str) -> bool:
    """Whether ``stamp`` falls in ``label``: a quarter (``Q4``), a month (``Nov``) or several joined by ``+``."""
    for part in label.lower().split("+"):
        if part.startswith("q") and part[1:].isdigit():
            if stamp.quarter == int(part[1:]):
                return True
        elif stamp.month == _MONTHS[part[:3]]:
            return True
    return False


def _period_totals(call: DocumentedCall, tables: dict[str, pd.DataFrame],
                   labels: set[str]) -> dict[str, float]:
    """The sentence's outcome curve, totalled over each named calendar period within its window."""
    from misata.engines import FactEngine
    from misata.story_parser import StoryParser

    kwargs = {} if call.rows is None else {"default_rows": call.rows}
    schema = StoryParser().parse(call.sentence, **kwargs)
    curves = schema.outcome_curves or []
    assert curves, "the sentence states a direction but declares no outcome curve"
    curve = curves[0]
    df = tables[curve.table]
    counts = curve.value_mode == "count"
    values = pd.Series(1.0, index=df.index) if counts else pd.to_numeric(df[curve.column], errors="coerce")
    stamps = pd.to_datetime(df[curve.time_column], errors="coerce")
    totals = dict.fromkeys(labels, 0.0)
    for bucket in FactEngine().period_buckets(curve, schema.get_columns(curve.table)):
        in_bucket = (stamps >= bucket.start) & (stamps < bucket.end)
        for label in labels:
            if _in_period(pd.Timestamp(bucket.start), label):
                totals[label] += float(values[in_bucket].sum())
    return totals


def _check_counts(expect: Expect, tables) -> None:
    for table, n in expect.counts.items():
        assert len(tables[table]) == n, f"{table}: {len(tables[table])} rows, stated {n}"


def _check_rates(expect: Expect, tables) -> None:
    for (table, column), rate in expect.rates.items():
        df = tables[table]
        hits = int(df[column].eq(True).sum())
        assert hits == round_half_up(rate * len(df)), (
            f"{table}.{column}: {hits} of {len(df)} rows, stated {rate:g}")


def _check_attributes(expect: Expect, tables) -> None:
    for (table, column), labels in expect.attributes.items():
        seen = {str(v) for v in tables[table][column].dropna().unique()}
        assert seen and seen <= labels, f"{table}.{column} holds {sorted(seen)}, stated {sorted(labels)}"


def _period_rates(call: DocumentedCall, tables: dict[str, pd.DataFrame], column: str,
                  labels: set[str]) -> dict[str, float]:
    """The share of rows carrying the rate curve's counted value of ``column``, in each named period."""
    from misata.story_parser import StoryParser

    kwargs = {} if call.rows is None else {"default_rows": call.rows}
    schema = StoryParser().parse(call.sentence, **kwargs)
    [curve] = [c for c in schema.rate_curves or [] if c.column == column]
    df = tables[curve.table]
    hit = df[column] == curve.true_value
    stamps = pd.to_datetime(df[curve.time_column], errors="coerce")
    rates = {}
    for label in labels:
        in_period = stamps.map(lambda stamp, lab=label: pd.notna(stamp) and _in_period(stamp, lab))
        assert in_period.any(), f"no {curve.table} row falls in {label}"
        rates[label] = float(hit[in_period].mean())
    return rates


def _check_rate_directions(expect: Expect, call: DocumentedCall, tables) -> None:
    for column, left, op, right in expect.rate_directions:
        rates = _period_rates(call, tables, column, {left, right})
        assert _COMPARE[op](rates[left], rates[right]), (
            f"{column} rate {left} {op} {right} fails: {rates[left]:.4f} vs {rates[right]:.4f}")


def _check_directions(expect: Expect, call: DocumentedCall, tables) -> None:
    if not expect.directions:
        return
    labels = {p for left, _, right in expect.directions for p in (left, right)}
    totals = _period_totals(call, tables, labels)
    for left, op, right in expect.directions:
        assert _COMPARE[op](totals[left], totals[right]), (
            f"{left} {op} {right} fails: {totals[left]:,.2f} vs {totals[right]:,.2f}")


# The whole set takes over two minutes; CI runs it with the rest of tests/.
@pytest.mark.slow
@pytest.mark.parametrize("call", _runs(), ids=_run_id)
def test_documented_sentence(call: DocumentedCall):
    expect = EXAMPLES.get(call.sentence)
    if expect is None:
        pytest.fail(f"{call.sentence!r} ({call.path}) has no registry entry")
    kwargs = {"seed": call.seed, **dict(call.options)}
    if call.rows is not None:
        kwargs["rows"] = call.rows
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate(call.sentence, **kwargs)

    refused = tuple(c.text for c in tables.report.not_honored)
    assert refused == expect.not_honored, "\n" + tables.report.summary()
    _check_counts(expect, tables)
    _check_rates(expect, tables)
    _check_attributes(expect, tables)
    _check_directions(expect, call, tables)
    _check_rate_directions(expect, call, tables)
