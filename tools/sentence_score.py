"""Score the sentence corpus: how many sentences are read as their own words state.

    python tools/sentence_score.py                      # per-category table
    python tools/sentence_score.py --failures [CATEGORY]  # every failing entry and why
    python tools/sentence_score.py --check              # exit 1 on a regression or a stale baseline
    python tools/sentence_score.py --write              # record the passing ids in baseline.json
    python tools/sentence_score.py --parse-only         # judge the parsed schemas alone, quickly

Each file in ``tests/sentence_corpus/`` holds the entries of one category.
An entry names a sentence and the facts its words state: the domain, the
tables, row counts, rates, label sets, children per parent, the time window
and the phrases that must be reported as not honoured. ``baseline.json``
lists the passing ids and is a ratchet: ``--write`` refuses to drop an id
that passed before.

An entry passes when parsing raised nothing, every fact it states holds on
the schema ``StoryParser`` builds, and the same facts hold on rows generated
from that schema with each of ``SEEDS``. On the rows, every claim the parse
reports as honoured must survive ``misata.interpretation.measure``; row
counts and declared rates must be exact; labels must lie within the stated
set; every parent must hold the stated number of children; and every date
the window bounds must fall inside it.

Two kinds of entry are judged on the parse alone, and the table counts them
apart from the entries judged on rows: an entry whose schema holds more than
``ROW_BUDGET`` rows across its tables (a sentence stating "1bn
transactions"), and an entry that states nothing but refusals and whose
sentence is read as no claim at all. ``--parse-only`` judges every entry on
the parse alone; it cannot write the baseline.
"""

from __future__ import annotations

import argparse
import json
import multiprocessing
import os
import sys
import warnings
from collections.abc import Iterator, Mapping
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
CORPUS_DIR = ROOT / "tests" / "sentence_corpus"
BASELINE = CORPUS_DIR / "baseline.json"

CATEGORIES: tuple[str, ...] = ("counts", "numbers", "relationships", "rates", "negation",
                               "windows", "attributes", "domains", "multi_sentence", "refusal")
MINIMUM_ENTRIES: dict[str, int] = {"counts": 45, "numbers": 55, "relationships": 40, "rates": 45,
                                   "negation": 40, "windows": 45, "attributes": 35, "domains": 45,
                                   "multi_sentence": 25, "refusal": 30}
ENTRY_KEYS = frozenset({"id", "sentence", "rows", "today", "domain", "tables", "counts", "rates",
                        "labels", "relationships", "window", "refused", "note"})
#: Date columns that describe something other than an event in the window: a
#: birth, an expiry, a maturity, a due date or the end of a term. Kept apart
#: from ``misata.story_windows`` on purpose, so the scorer judges independently.
EXEMPT_DATE_WORDS: tuple[str, ...] = ("birth", "dob", "expir", "valid_until", "maturity", "due_date",
                                      "end_date")

DEFAULT_ROWS = 1000
RATE_TOLERANCE = 1e-6
#: The seeds every entry's rows are generated with.
SEEDS: tuple[int, ...] = (42, 7)
#: The most rows, summed over its tables, an entry's schema may hold for its rows to be generated.
ROW_BUDGET = 1_000_000
#: Facts an entry states that only rows can carry; an entry stating none of them, whose
#: sentence is read as no claim, is judged on the parse alone.
ROW_FACTS = ("counts", "rates", "labels", "relationships", "window")


@dataclass(frozen=True)
class EntryResult:
    """Whether one corpus entry passed, and every stated fact that did not hold."""

    id: str
    category: str
    sentence: str
    passed: bool
    failures: tuple[str, ...]
    #: ``"rows"`` when generated rows were measured, ``"parse"`` when only the schema was judged.
    measured: str = "parse"


# --- loading -----------------------------------------------------------------

def load_corpus(directory: Path = CORPUS_DIR) -> dict[str, list[dict[str, Any]]]:
    """Every category's entries, read from ``<category>.yaml`` in ``directory``."""
    corpus: dict[str, list[dict[str, Any]]] = {}
    for category in CATEGORIES:
        document = yaml.safe_load((directory / f"{category}.yaml").read_text(encoding="utf-8"))
        if set(document) != {"category", "entries"} or document["category"] != category:
            raise ValueError(f"{category}.yaml must hold exactly 'category: {category}' and 'entries'")
        corpus[category] = list(document["entries"] or [])
    return corpus


# --- scoring -----------------------------------------------------------------

def _category(entry_id: str) -> str:
    return entry_id.rsplit("-", 1)[0]


def _iso(value: Any) -> str:
    """A YAML date, datetime or ISO string as ``YYYY-MM-DD``."""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)[:10]


def _domain(parser: Any) -> str:
    if parser.detected_domain:
        return str(parser.detected_domain)
    return "composed" if getattr(parser, "_composed_structurally", False) else "generic"


def _column(schema: Any, table: str, column: str) -> Any:
    return next((c for c in schema.get_columns(table) if c.name == column), None)


def _flat_point(curve: Any, rate: float) -> bool:
    points = list(curve.rate_points or [])
    return (len(points) == 1 and points[0].get("period") == "all"
            and abs(float(points[0].get("rate", -1.0)) - rate) <= RATE_TOLERANCE)


def _rate_holds(schema: Any, key: str, rate: float) -> bool:
    """Whether ``table.column`` or ``table.column=value`` carries ``rate`` over its whole table."""
    target, _, value = key.partition("=")
    table, _, column = target.partition(".")
    curves = [c for c in (schema.rate_curves or []) if c.table == table and c.column == column]
    if value:
        return any(str(c.true_value) == value and _flat_point(c, rate) for c in curves)
    col = _column(schema, table, column)
    if col is not None and col.type == "boolean":
        incidence = (col.distribution_params or {}).get("exact_incidence") or {}
        if (incidence.get("mode") == "exact"
                and abs(float(incidence.get("rate", -1.0)) - rate) <= RATE_TOLERANCE):
            return True
    return any(c.true_value is True and _flat_point(c, rate) for c in curves)


def _check_domain(entry: Mapping[str, Any], parser: Any, schema: Any) -> Iterator[str]:
    if "domain" in entry and _domain(parser) != entry["domain"]:
        yield f"domain: expected {entry['domain']}, read as {_domain(parser)}"


def _check_tables(entry: Mapping[str, Any], parser: Any, schema: Any) -> Iterator[str]:
    if "tables" not in entry:
        return
    built = {t.name for t in schema.tables}
    if built != set(entry["tables"]):
        yield f"tables: expected {sorted(entry['tables'])}, built {sorted(built)}"


def _check_counts(entry: Mapping[str, Any], parser: Any, schema: Any) -> Iterator[str]:
    for table, n in (entry.get("counts") or {}).items():
        built = schema.get_table(table)
        if built is None:
            yield f"counts: no table {table}"
        elif built.row_count != n:
            yield f"counts: {table} has {built.row_count} rows, expected {n}"


def _check_rates(entry: Mapping[str, Any], parser: Any, schema: Any) -> Iterator[str]:
    for key, rate in (entry.get("rates") or {}).items():
        if not _rate_holds(schema, key, float(rate)):
            yield f"rates: {key} is not declared at {rate}"


def _check_labels(entry: Mapping[str, Any], parser: Any, schema: Any) -> Iterator[str]:
    for key, labels in (entry.get("labels") or {}).items():
        table, _, column = key.partition(".")
        col = _column(schema, table, column)
        if col is None:
            yield f"labels: no column {key}"
            continue
        choices = {str(x) for x in (col.distribution_params or {}).get("choices") or []}
        if choices != {str(x) for x in labels}:
            yield f"labels: {key} has {sorted(choices)}, expected {sorted(str(x) for x in labels)}"


def _relationship_failures(schema: Any, stated: Mapping[str, Any]) -> Iterator[str]:
    parent, child = stated["parent"], stated["child"]
    rel = next((r for r in schema.relationships or []
                if r.parent_table == parent and r.child_table == child), None)
    if rel is None:
        yield f"relationships: no relationship {parent} -> {child}"
        return
    if "min" in stated and rel.min_children != stated["min"]:
        yield f"relationships: {parent} -> {child} min_children is {rel.min_children}, expected {stated['min']}"
    if "max" in stated and getattr(rel, "max_children", None) != stated["max"]:
        yield (f"relationships: {parent} -> {child} max_children is "
               f"{getattr(rel, 'max_children', None)}, expected {stated['max']}")
    if "mean" in stated:
        from misata.simulator import round_half_up

        parents, children = schema.get_table(parent), schema.get_table(child)
        expected = round_half_up(stated["mean"] * parents.row_count)
        if children.row_count != expected:
            yield (f"relationships: {child} has {children.row_count} rows, expected {expected} "
                   f"for {stated['mean']} per {parent}")


def _check_relationships(entry: Mapping[str, Any], parser: Any, schema: Any) -> Iterator[str]:
    for stated in entry.get("relationships") or []:
        yield from _relationship_failures(schema, stated)


def _derived_bound(params: Mapping[str, Any]) -> Any:
    """The bound on a time derived from another: ``latest``, or an ISO ``max_date``."""
    if not (params.get("after_column") or params.get("relative_to")):
        return None
    for key in ("latest", "max_date"):
        bound = params.get(key)
        if isinstance(bound, str) and bound != "today":
            return bound
    return None


def _owner_bound(schema: Any, table: str, column: str) -> Any:
    """The end of the lifecycle that writes the column, or the instant of a rule that pends it past one."""
    for lifecycle in getattr(schema, "lifecycles", None) or []:
        if lifecycle.table == table and column in lifecycle.timestamp_columns() and lifecycle.end:
            return lifecycle.end
    owner = schema.get_table(table)
    for rule in getattr(owner, "constraints", None) or []:
        if (rule.type == "when_then" and rule.when_column == column and rule.when_op in (">", ">=")
                and isinstance(rule.when_value, str)):
            return rule.when_value
    return None


def _date_column_in_window(schema: Any, table: str, column: Any, start: str, end: str) -> bool:
    """Whether the column's literal range lies in the window, or its bound keeps it by the window's end.

    A time derived from another is bounded by ``latest`` (or an ISO
    ``max_date``); a lifecycle timestamp by its lifecycle's ``end``; a time a
    rule reads as not yet happened past an instant by that instant.
    """
    params = column.distribution_params or {}
    bound = _derived_bound(params) or _owner_bound(schema, table, column.name)
    if bound is not None:
        return _iso(bound) <= end
    low, high = params.get("start"), params.get("end")
    return low is not None and high is not None and _iso(low) >= start and _iso(high) <= end


def _check_window(entry: Mapping[str, Any], parser: Any, schema: Any) -> Iterator[str]:
    if "window" not in entry:
        return
    start, end = _iso(entry["window"]["start"]), _iso(entry["window"]["end"])
    for table, columns in (schema.columns or {}).items():
        for column in columns:
            if column.type not in ("date", "datetime"):
                continue
            if _exempt(column.name):
                continue
            if not _date_column_in_window(schema, table, column, start, end):
                yield f"window: {table}.{column.name} is not bounded by {start}..{end}"


def _check_refused(entry: Mapping[str, Any], parser: Any, schema: Any) -> Iterator[str]:
    expected = tuple(entry.get("refused") or ())
    reported = tuple(c.text for c in parser.interpretation().not_honored)
    if reported != expected:
        yield f"refused: expected {list(expected)}, reported {list(reported)}"


_CHECKS = (_check_domain, _check_tables, _check_counts, _check_rates, _check_labels,
           _check_relationships, _check_window, _check_refused)


def _parse(entry: Mapping[str, Any]) -> tuple[Any, Any]:
    from misata.story_parser import StoryParser

    parser = StoryParser()
    options: dict[str, Any] = {"default_rows": entry.get("rows", DEFAULT_ROWS)}
    if "today" in entry:
        options["today"] = entry["today"]
    return parser, parser.parse(entry["sentence"], **options)


# --- the rows ----------------------------------------------------------------

def _shown(stamp: Any) -> str:
    return str(stamp.strftime("%Y-%m-%d") if stamp == stamp.normalize() else stamp.isoformat())


def _rows_counts(entry: Mapping[str, Any], schema: Any, tables: Mapping[str, Any]) -> Iterator[str]:
    for table, n in (entry.get("counts") or {}).items():
        rows = len(tables[table]) if table in tables else None
        if rows != n:
            yield f"counts: {table} has {rows} rows, expected {n}"


def _rows_rates(entry: Mapping[str, Any], schema: Any, tables: Mapping[str, Any]) -> Iterator[str]:
    """A whole-table rate holds as whole rows: ``round_half_up(rate × rows)`` of them carry the value."""
    from misata.simulator import round_half_up

    for key, rate in (entry.get("rates") or {}).items():
        target, _, value = key.partition("=")
        table, _, column = target.partition(".")
        df = tables.get(table)
        if df is None or column not in df.columns:
            yield f"rates: no column {target} in the rows"
            continue
        hits = int((df[column].astype(str) == value).sum() if value else df[column].eq(True).sum())
        expected = round_half_up(float(rate) * len(df))
        if hits != expected:
            carried = repr(value) if value else "true"
            yield f"rates: {target} is {carried} on {hits} of {len(df)} rows, expected {expected}"


def _rows_labels(entry: Mapping[str, Any], schema: Any, tables: Mapping[str, Any]) -> Iterator[str]:
    for key, labels in (entry.get("labels") or {}).items():
        table, _, column = key.partition(".")
        df = tables.get(table)
        if df is None or column not in df.columns:
            yield f"labels: no column {key} in the rows"
            continue
        named = {str(x) for x in labels}
        stray = sorted({str(v) for v in df[column].dropna().unique()} - named)
        if stray:
            yield f"labels: {key} holds {', '.join(map(repr, stray))}, outside {sorted(named)}"


def _children_failure(stated: Mapping[str, Any], rel: Any, tables: Mapping[str, Any]) -> str | None:
    from misata.simulator import round_half_up

    parent, child = stated["parent"], stated["child"]
    parents, children = tables.get(parent), tables.get(child)
    if (parents is None or children is None or rel.parent_key not in parents.columns
            or rel.child_key not in children.columns):
        return f"relationships: no {parent}.{rel.parent_key} and {child}.{rel.child_key} in the rows"
    if "mean" in stated and len(children) != round_half_up(stated["mean"] * len(parents)):
        return (f"relationships: {len(children)} {child} rows over {len(parents)} {parent} rows, "
                f"expected {stated['mean']} per {parent}")
    per_parent = children[rel.child_key].value_counts().reindex(parents[rel.parent_key], fill_value=0)
    low, high = (int(per_parent.min()), int(per_parent.max())) if len(per_parent) else (0, 0)
    floor, ceiling = stated.get("min", 0), stated.get("max", high)
    if low < floor or high > ceiling:
        return (f"relationships: {parent} -> {child}: {low} to {high} per parent, "
                f"expected {floor} to {ceiling}")
    return None


def _rows_relationships(entry: Mapping[str, Any], schema: Any, tables: Mapping[str, Any]) -> Iterator[str]:
    for stated in entry.get("relationships") or []:
        rel = next((r for r in schema.relationships or []
                    if r.parent_table == stated["parent"] and r.child_table == stated["child"]), None)
        failure = _children_failure(stated, rel, tables) if rel is not None else None
        if failure:
            yield failure


def _exempt(name: str) -> bool:
    return any(word in name.lower() for word in EXEMPT_DATE_WORDS)


def _from_exempt(column: Any) -> bool:
    """Whether the column is a time derived from an exempt one: a hire date counted from a birth date."""
    params = column.distribution_params or {}
    anchor = params.get("after_column") or params.get("relative_to")
    return isinstance(anchor, str) and _exempt(anchor)


def _rows_window(entry: Mapping[str, Any], schema: Any, tables: Mapping[str, Any]) -> Iterator[str]:
    """Every date and time a window bounds, read off the rows, lies within the window's days.

    A time derived from an exempt date (a hire date counted from a birth date)
    starts before the window as its anchor does, so only the window's end bounds it.
    """
    import pandas as pd

    if "window" not in entry:
        return
    start, end = _iso(entry["window"]["start"]), _iso(entry["window"]["end"])
    first, last = pd.Timestamp(start), pd.Timestamp(end) + pd.Timedelta(days=1)
    for table, columns in (schema.columns or {}).items():
        df = tables.get(table)
        for column in columns:
            if (df is None or column.name not in df.columns or column.type not in ("date", "datetime")
                    or _exempt(column.name)):
                continue
            values = pd.to_datetime(df[column.name], errors="coerce").dropna()
            early = values.min() < first and not _from_exempt(column)
            if len(values) and (early or values.max() >= last):
                yield (f"window: {table}.{column.name} runs {_shown(values.min())} to "
                       f"{_shown(values.max())}, outside {start}..{end}")


def _rows_claims(parsed: Any, schema: Any, tables: Mapping[str, Any]) -> Iterator[str]:
    """Every claim the parse honours that the rows, measured, do not carry."""
    from misata.interpretation import measure

    measured = measure(parsed, tables, schema)
    for before, after in zip(parsed.claims, measured.claims, strict=True):
        if before.status == "honored" and after.status != "honored":
            yield f"measured: {before.text!r} does not hold: {after.reason}"


_ROW_CHECKS = (_rows_counts, _rows_rates, _rows_labels, _rows_relationships, _rows_window)


def rows_failures(entry: Mapping[str, Any], parsed: Any, schema: Any,
                  tables: Mapping[str, Any]) -> Iterator[str]:
    """Each fact the entry states, and each claim the parse honours, that the rows contradict."""
    yield from _rows_claims(parsed, schema, tables)
    for check in _ROW_CHECKS:
        yield from check(entry, schema, tables)


def _generated(entry: Mapping[str, Any], seed: int) -> tuple[str, ...]:
    import misata

    try:
        parser, schema = _parse(entry)
        schema.seed = seed
        parsed = parser.interpretation()
        tables = misata.generate_from_schema(schema)
        failures = tuple(rows_failures(entry, parsed, schema, tables))
    except Exception as error:  # noqa: BLE001 - a generation error fails the entry and is reported
        failures = (f"{type(error).__name__}: {error}",)
    return tuple(f"rows (seed {seed}): {f}" for f in failures)


def _rows_measurable(entry: Mapping[str, Any], parser: Any, schema: Any) -> bool:
    """Whether the entry's rows fit the budget and state, or are read as, anything rows can carry."""
    if sum(t.row_count for t in schema.tables) > ROW_BUDGET:
        return False
    read = any(c.status != "not_honored" for c in parser.interpretation().claims)
    return read or any(fact in entry for fact in ROW_FACTS)


def score_entry(entry: Mapping[str, Any], rows: bool = True) -> EntryResult:
    """Parse the entry's sentence and check every fact the entry states.

    With ``rows``, the facts are also checked on rows generated with each of
    ``SEEDS``, unless the entry is one the parse alone judges (see the module).
    """
    measured = "parse"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            parser, schema = _parse(entry)
            failures = tuple(f for check in _CHECKS for f in check(entry, parser, schema))
            if rows and _rows_measurable(entry, parser, schema):
                measured = "rows"
                failures += tuple(f for seed in SEEDS for f in _generated(entry, seed))
        except Exception as error:  # noqa: BLE001 - any error fails the entry and is reported with it
            failures = (f"{type(error).__name__}: {error}",)
    return EntryResult(id=entry["id"], category=_category(entry["id"]), sentence=entry["sentence"],
                       passed=not failures, failures=failures, measured=measured)


def _score_rows(entry: Mapping[str, Any]) -> EntryResult:
    return score_entry(entry, rows=True)


def _score_parse(entry: Mapping[str, Any]) -> EntryResult:
    return score_entry(entry, rows=False)


def score_corpus(corpus: Mapping[str, list[dict[str, Any]]], rows: bool = True) -> dict[str, list[EntryResult]]:
    """Every entry's result, by category.

    Generating rows is spread over a freshly started process per CPU, each of
    which imports this module by name; the results do not depend on how the
    entries are spread.
    """
    entries = [e for es in corpus.values() for e in es]
    workers = os.cpu_count() or 1
    if rows and workers > 1:
        with ProcessPoolExecutor(workers, mp_context=multiprocessing.get_context("spawn")) as pool:
            scored = list(pool.map(_score_rows, entries))
    else:
        scored = [_score_rows(e) if rows else _score_parse(e) for e in entries]
    by_id = {r.id: r for r in scored}
    return {category: [by_id[e["id"]] for e in es] for category, es in corpus.items()}


# --- the ratchet -------------------------------------------------------------

def read_baseline(path: Path = BASELINE) -> dict[str, dict[str, Any]]:
    """The recorded ``{"<category>": {"total": N, "passing": [ids]}}``; empty when none is recorded."""
    if not path.exists():
        return {}
    data: dict[str, dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
    return data


def write_baseline(results: Mapping[str, list[EntryResult]], path: Path = BASELINE) -> None:
    """Record each category's total and the ids that pass."""
    data = {category: {"total": len(entries), "passing": sorted(r.id for r in entries if r.passed)}
            for category, entries in results.items()}
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def regressions(results: Mapping[str, list[EntryResult]],
                baseline: Mapping[str, Mapping[str, Any]]) -> list[EntryResult]:
    """Entries the baseline records as passing that now fail."""
    return [r for category, entries in results.items()
            for r in entries
            if r.id in set(baseline.get(category, {}).get("passing", ())) and not r.passed]


def stale(results: Mapping[str, list[EntryResult]], baseline: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Categories whose recorded total or passing ids no longer match the results."""
    out = []
    for category, entries in results.items():
        recorded = baseline.get(category, {})
        passing = {r.id for r in entries if r.passed}
        if recorded.get("total") != len(entries) or passing - set(recorded.get("passing", ())):
            out.append(category)
    return out


# --- command line ------------------------------------------------------------

def _print_table(results: Mapping[str, list[EntryResult]], baseline: Mapping[str, Mapping[str, Any]]) -> None:
    """Each category's passing entries, its total, the baseline's count and how many were judged on rows."""
    print(f"{'category':<16}{'passed':>8}{'total':>8}{'baseline':>10}{'on rows':>9}")
    totals = [0, 0, 0, 0]
    for category, entries in results.items():
        row = [sum(r.passed for r in entries), len(entries),
               len(baseline.get(category, {}).get("passing", ())),
               sum(r.measured == "rows" for r in entries)]
        print(f"{category:<16}{row[0]:>8}{row[1]:>8}{row[2]:>10}{row[3]:>9}")
        totals = [a + b for a, b in zip(totals, row, strict=True)]
    print(f"{'all':<16}{totals[0]:>8}{totals[1]:>8}{totals[2]:>10}{totals[3]:>9}")
    parse_only = sorted(r.id for entries in results.values() for r in entries if r.measured == "parse")
    if parse_only and totals[3]:
        print(f"judged on the parse alone: {', '.join(parse_only)}")


def _print_failures(results: Mapping[str, list[EntryResult]], category: str | None) -> None:
    for name, entries in results.items():
        if category and name != category:
            continue
        for r in entries:
            if r.passed:
                continue
            print(f"{r.id}: {r.sentence!r}")
            for failure in r.failures:
                print(f"    {failure}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--write", action="store_true", help="record the passing ids in baseline.json")
    action.add_argument("--check", action="store_true", help="fail on a regression or a stale baseline")
    action.add_argument("--failures", nargs="?", const="", metavar="CATEGORY",
                        help="print each failing entry, optionally of one category")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rows", dest="rows", action="store_true", default=True,
                      help="also check every entry on generated rows (the default)")
    mode.add_argument("--parse-only", dest="rows", action="store_false",
                      help="judge the parsed schemas alone, without generating rows")
    args = parser.parse_args(argv)
    if args.write and not args.rows:
        parser.error("--write records entries judged on rows; drop --parse-only")

    results = score_corpus(load_corpus(), rows=args.rows)
    baseline = read_baseline()
    lost = regressions(results, baseline)
    if args.failures is not None:
        _print_failures(results, args.failures or None)
        return 0
    if lost and (args.write or args.check):
        for r in lost:
            print(f"regression: {r.id}: {r.sentence!r}: {'; '.join(r.failures)}", file=sys.stderr)
        return 1
    if args.write:
        write_baseline(results)
        baseline = read_baseline()
    _print_table(results, baseline)
    if args.check and stale(results, baseline):
        print(f"stale baseline for {', '.join(stale(results, baseline))}: "
              "run python tools/sentence_score.py --write", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
