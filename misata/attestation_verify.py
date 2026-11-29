#!/usr/bin/env python3
"""Re-verify a Misata attestation against the files beside it.

    python verify.py            # the directory this script is in
    python verify.py DIR        # another attested directory

Reads ``attestation.intoto.json``, recomputes the SHA-256 of every subject
file, loads the tables into DuckDB and runs every invariant's SQL. Exits 0
when every digest matches and every invariant holds, and 1 otherwise.

It needs only the Python standard library and ``duckdb``, and shares no code
with the generator, so it can run wherever the data goes. Misata ships this
file unchanged as each attested directory's ``verify.py``.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Sequence
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Tuple

STATEMENT_FILE = "attestation.intoto.json"
STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
PREDICATE_TYPE = "https://misata.studio/attestation/certificate/v1"

_READERS = {
    ".csv": "read_csv_auto",
    ".tsv": "read_csv_auto",
    ".parquet": "read_parquet",
    ".json": "read_json_auto",
    ".jsonl": "read_json_auto",
}


def sha256_file(path: Path) -> str:
    """Hex SHA-256 of a file, read in 1 MiB blocks."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def format_value(value: Any, value_type: str, like: str = "") -> str:
    """Write ``value`` the way its invariant writes its expected value.

    Decimals take the number of places that ``like`` (the expected string)
    has, so a sum observed as 209999.99999999997 reads as 210000.00 and two
    float renderings can never disagree about equality.
    """
    if value is None:
        return "null"
    if value_type == "boolean":
        return "true" if bool(value) else "false"
    if value_type == "string":
        return str(value)
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return str(value)
    places = 0 if value_type == "integer" else len(like.partition(".")[2])
    return canonical_decimal(number, places)


def canonical_decimal(number: Decimal, places: int) -> str:
    """``number`` at ``places`` decimals, half-even, with zero never negative.

    A float sum that cancels to -1e-10 rounds to -0.00, which is zero and
    must read the same as 0.00.
    """
    rounded = number.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_EVEN)
    return str(rounded.copy_abs() if rounded.is_zero() else rounded)


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def load_statement(directory: Path) -> Dict[str, Any]:
    """The Statement in ``directory``, checked for its type and predicate type."""
    statement: Dict[str, Any] = json.loads((directory / STATEMENT_FILE).read_text(encoding="utf-8"))
    if statement.get("_type") != STATEMENT_TYPE:
        raise ValueError(f"{STATEMENT_FILE} is not an in-toto v1 Statement")
    if statement.get("predicateType") != PREDICATE_TYPE:
        raise ValueError(f"{STATEMENT_FILE} does not carry a Misata certificate predicate")
    return statement


def subject_path(directory: Path, name: str) -> Path:
    """Resolve a subject name inside ``directory``, refusing anything outside it."""
    relative = PurePosixPath(name)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"subject {name!r} points outside the attested directory")
    return directory.joinpath(*relative.parts)


def check_subjects(directory: Path, subjects: List[Dict[str, Any]]) -> List[str]:
    """One problem line per subject that is missing or whose digest differs."""
    problems = []
    for subject in subjects:
        name = subject["name"]
        path = subject_path(directory, name)
        if not path.is_file():
            problems.append(f"{name}: missing")
            continue
        actual = sha256_file(path)
        if actual != subject["digest"]["sha256"]:
            problems.append(f"{name}: sha256 {actual[:12]} does not match the attested "
                            f"{subject['digest']['sha256'][:12]}")
    return problems


#: The types ``annotations.columnTypes`` may give a column of a row-format file.
COLUMN_TYPES = ("BIGINT", "DOUBLE", "DATE", "TIMESTAMP", "BOOLEAN", "VARCHAR")
#: Readers told to read a ``VARCHAR`` column as text, so its stored text is
#: kept as written rather than parsed (``yes`` to true, ``001`` to 1) and cast back.
_TEXT_READERS = ("read_csv_auto",)


def _cast(column: str, sql_type: str, finite: bool) -> str:
    """``column`` through ``TRY_CAST`` to ``sql_type``, a non-finite result read as null when ``finite``."""
    cast = f"TRY_CAST({_ident(column)} AS {sql_type})"
    return f"CASE WHEN isfinite({cast}) THEN {cast} END" if finite else cast


def typed_source(source: str, column_types: dict[str, str], *, reader: bool = False,
                 finite: frozenset[str] = frozenset()) -> str:
    """``source`` with each column of ``column_types`` read through ``TRY_CAST`` to its type.

    ``source`` is a table name or a table function. When it is a file reader
    (``reader=True``) it is read whole inside a subquery with ``OFFSET 0``,
    which the optimiser does not fold, before the casts apply: a cast placed
    directly on a CSV reader is pushed into it and applied strictly, so one
    unparsable value would stop the read instead of reading as null. A table
    or view needs no such fence. A column named in ``finite`` reads NaN and
    infinite values as null. Every other column is read as the source gives it.
    """
    if not column_types:
        return source
    casts = ", ".join(f"{_cast(column, sql_type, column in finite)} AS {_ident(column)}"
                      for column, sql_type in column_types.items())
    inner = f"(SELECT * FROM {source} OFFSET 0)" if reader else source
    return f"(SELECT * REPLACE ({casts}) FROM {inner})"


def _annotated(directory: Path, paths: list[Path], column_types: dict[str, str]) -> str:
    """The files at ``paths`` read as one table, each column of ``columnTypes`` as its type.

    ``columnTypes`` may name only ``COLUMN_TYPES``. A delimited-text reader
    reads a ``VARCHAR`` column as text itself; every other column, and a
    ``VARCHAR`` column of any other format, is read through ``typed_source``.
    """
    unknown = sorted(t for t in column_types.values() if t not in COLUMN_TYPES)
    if unknown:
        raise ValueError(f"unsupported column type(s) {', '.join(unknown)}; "
                         f"expected {', '.join(COLUMN_TYPES)}")
    text: list[str] = []
    if _reader(paths) in _TEXT_READERS:
        text = sorted(column for column, sql_type in column_types.items()
                      if sql_type == "VARCHAR")
        column_types = {column: sql_type for column, sql_type in column_types.items()
                        if column not in text}
    return typed_source(_source(directory, paths, text), column_types, reader=True)


def connect(directory: Path, subjects: List[Dict[str, Any]]) -> Any:
    """A DuckDB connection with one view per table.

    A subject's ``annotations.tables`` names the tables it holds; without it,
    the file holds one table named by its stem. A table spread over several
    Parquet parts is read as one, with Hive partition columns taken from the
    folder names. A DuckDB file is attached read-only. A row-format subject's
    ``annotations.columnTypes`` maps columns its reader would type otherwise
    than their schema declares to the declared type; they are read through
    ``TRY_CAST`` to it, and every other column as the reader detects it.
    """
    import duckdb

    con = duckdb.connect()
    # Date bucketing of zoned timestamps must not depend on the machine
    # running the check, so every session evaluates in UTC.
    con.execute("SET TimeZone = 'UTC'")
    parts: Dict[str, List[Path]] = {}
    column_types: dict[str, dict[str, str]] = {}
    for index, subject in enumerate(subjects):
        path = subject_path(directory, subject["name"])
        annotations = subject.get("annotations") or {}
        tables = annotations.get("tables") or [path.stem]
        if path.suffix.lower() == ".duckdb":
            alias = f"attested_{index}"
            con.execute(f"ATTACH {_literal(str(path.resolve()))} AS {alias} (READ_ONLY)")
            for table in tables:
                con.execute(f"CREATE VIEW {_ident(table)} AS SELECT * FROM {alias}.{_ident(table)}")
            continue
        for table in tables:
            parts.setdefault(table, []).append(path)
            column_types.setdefault(table, {}).update(annotations.get("columnTypes") or {})
    for table, paths in parts.items():
        # Row formats are parsed once into a table; Parquet is columnar and
        # stays a view, so a large dataset is never copied into memory.
        kind = "VIEW" if all(p.suffix.lower() == ".parquet" for p in paths) else "TABLE"
        source = _annotated(directory, paths, column_types.get(table, {}))
        con.execute(f"CREATE {kind} {_ident(table)} AS SELECT * FROM {source}")
    return con


def detected_types(directory: Path, path: Path) -> dict[str, str]:
    """Each column of the file at ``path`` with the DuckDB type its reader detects."""
    import duckdb

    with duckdb.connect() as con:
        rows = con.execute(f"DESCRIBE SELECT * FROM {_source(directory, [path])}").fetchall()
    return {str(row[0]): str(row[1]) for row in rows}


def unconverted(directory: Path, path: Path, column_types: dict[str, str]) -> dict[str, int]:
    """How many stored values of each column, neither null nor blank, do not convert to its type."""
    import duckdb

    raw = f"(SELECT * FROM {_source(directory, [path])} OFFSET 0)"
    counts: dict[str, int] = {}
    with duckdb.connect() as con:
        for column, sql_type in column_types.items():
            name = _ident(column)
            row = con.execute(f"SELECT COUNT(*) FROM {raw} WHERE {name} IS NOT NULL "
                              f"AND TRIM(CAST({name} AS VARCHAR)) <> '' "
                              f"AND TRY_CAST({name} AS {sql_type}) IS NULL").fetchone()
            counts[column] = int(row[0]) if row else 0
    return counts


def _reader(paths: list[Path]) -> str:
    """The one DuckDB table function that reads every file in ``paths``."""
    suffixes = {p.suffix.lower() for p in paths}
    reader = _READERS.get(suffixes.pop()) if len(suffixes) == 1 else None
    if reader is None:
        raise ValueError(f"no single DuckDB reader for {', '.join(p.name for p in paths)}")
    return reader


def _source(directory: Path, paths: List[Path], text_columns: Sequence[str] = ()) -> str:
    """The DuckDB table function reading ``paths`` as one table.

    ``text_columns`` are read as text by a delimited-text reader, which
    would otherwise parse them.
    """
    reader = _reader(paths)
    options = ""
    if text_columns and reader in _TEXT_READERS:
        listed_types = ", ".join(f"{_literal(column)}: 'VARCHAR'" for column in text_columns)
        options = f", types = {{{listed_types}}}"
    if len(paths) == 1 and reader != "read_parquet":
        return f"{reader}({_literal(str(paths[0].resolve()))}{options})"
    listed = "[" + ", ".join(_literal(str(p.resolve())) for p in paths) + "]"
    hive = any("=" in part for p in paths for part in p.relative_to(directory).parts[:-1])
    return (f"{reader}({listed}, hive_partitioning = {str(hive).lower()}"
            + (", union_by_name = true)" if reader == "read_parquet" else f"{options})"))


def evaluate(con: Any, invariant: Dict[str, Any]) -> Tuple[str, bool]:
    """Run one invariant; return the observed value as written and whether it held."""
    try:
        # Read to the end: DuckDB 2 keeps a partly read result open on its
        # connection and refuses the next statement until it is finished.
        rows = con.execute(invariant["sql"]).fetchall()
    except Exception as exc:  # noqa: BLE001 - any SQL failure is a failed invariant
        return f"error: {str(exc).splitlines()[0]}", False
    observed = format_value(rows[0][0] if rows else None, invariant["valueType"], invariant["expected"])
    if invariant.get("comparator") == "within_tolerance":
        return observed, within_tolerance(observed, invariant["expected"], invariant["tolerance"])
    if invariant.get("comparator") == "gt":
        return observed, greater_than(observed, invariant["expected"])
    return observed, observed == invariant["expected"]


def greater_than(observed: str, expected: str) -> bool:
    """``observed > expected`` in exact decimals; a non-numeric observation is False."""
    try:
        return Decimal(observed) > Decimal(expected)
    except InvalidOperation:
        return False


def within_tolerance(observed: str, expected: str, tolerance: str) -> bool:
    """``|observed - expected| <= tolerance * |expected|``, in exact decimals."""
    try:
        got, want, rel = Decimal(observed), Decimal(expected), Decimal(tolerance)
    except InvalidOperation:
        return False
    return abs(got - want) <= rel * abs(want)


def verify(directory: Path) -> Tuple[bool, List[str]]:
    """Check every digest and every invariant; return the verdict and a report."""
    statement = load_statement(directory)
    subjects = statement["subject"]
    problems = check_subjects(directory, subjects)
    lines = [f"FAIL  {p}" for p in problems] or [
        f"ok    {len(subjects)} file(s) match their attested sha256"]

    present = [s for s in subjects if subject_path(directory, s["name"]).is_file()]
    try:
        con = connect(directory, present)
    except ImportError:
        raise
    except Exception as exc:  # noqa: BLE001 - unreadable files are a failed check
        lines.append(f"FAIL  the attested files cannot be read: {str(exc).splitlines()[0]}")
        return False, lines
    predicate = statement["predicate"]
    invariants = predicate["invariants"]
    broken = 0
    for invariant in invariants:
        observed, held = evaluate(con, invariant)
        if not held:
            broken += 1
            lines.append(f"FAIL  {invariant['id']}: expected {invariant['expected']}, "
                         f"observed {observed}")
    rule_failures, rule_lines = _verify_rules(con, predicate)
    con.close()
    lines.extend(rule_lines)
    verdict = "ok  " if broken == 0 and rule_failures == 0 else "FAIL"
    closing = f"{verdict}  {len(invariants) - broken} of {len(invariants)} invariant(s) hold"
    if "rules" in predicate:
        unexercised = sum(1 for e in predicate["rules"] if e.get("status") == "not_exercised")
        closing += f"; {len(predicate['rules'])} rule(s), {unexercised} not exercised"
    lines.append(closing)
    return not problems and broken == 0 and rule_failures == 0, lines


#: The fields ``evaluate`` reads from a rule entry's ``exercised`` query.
_EXERCISED_KEYS = frozenset({"sql", "valueType", "expected"})


def _verify_rules(con: Any, predicate: Dict[str, Any]) -> Tuple[int, List[str]]:
    """Check the ``rules`` section; return how many entries fail the run and the report lines.

    An entry that was not exercised when the certificate was written is a
    warning, and a failure, reported as one, when the certificate requires
    every rule to be exercised. Any other entry re-runs its ``exercised`` query, which must
    still hold: a rule that stopped selecting rows no longer proves anything.
    An exercised entry without a complete query cannot be re-checked and fails,
    as does one whose violation invariant is absent from ``invariants``: the
    rule's verdict is that invariant, so without it nothing was certified.
    """
    failures = 0
    lines: List[str] = []
    certified = {invariant.get("id") for invariant in predicate["invariants"]}
    for entry in predicate.get("rules", []):
        name, exercised = entry.get("id", "an unnamed rule"), entry.get("exercised")
        if entry.get("status") == "not_exercised":
            required = bool(predicate.get("requireExercised"))
            lines.append(f"{'FAIL' if required else 'warn'}  {name}: not exercised "
                         f"({entry.get('reason') or 'no reason given'})")
            failures += required
        elif not isinstance(exercised, dict) or not _EXERCISED_KEYS <= exercised.keys():
            lines.append(f"FAIL  {name}: malformed rule entry")
            failures += 1
        elif entry.get("invariant") not in certified:
            lines.append(f"FAIL  {name}: invariant {entry.get('invariant')} missing")
            failures += 1
        elif not evaluate(con, exercised)[1]:
            lines.append(f"FAIL  {name}: no longer exercised")
            failures += 1
    return failures, lines


def main(argv: Optional[List[str]] = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    directory = Path(args[0]) if args else Path(__file__).resolve().parent
    try:
        ok, lines = verify(directory)
    except ImportError:
        print("FAIL  this check needs DuckDB: pip install duckdb")
        return 2
    except (OSError, ValueError, KeyError) as exc:
        print(f"FAIL  cannot verify {directory}: {exc}")
        return 1
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
