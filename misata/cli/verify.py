"""Commands that check data and schemas without generating anything.

``validate``, ``validate-data``, ``quality``, ``audit``, ``attest``, ``check``,
``realism``, ``lint``, ``explain`` and ``provenance``.
"""

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import click
import pandas as pd
import yaml
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table as RichTable

from misata import SchemaConfig, __version__
from misata.cli._common import _attestation_data, _load_schema, console, main, print_banner
from misata.cli_output import EXIT_FAILED, EXIT_OK, EXIT_USAGE, emit, fail
from misata.yaml_schema import load_yaml_schema


@main.command("validate-data")
@click.option(
    "--data-dir",
    "-d",
    type=click.Path(exists=True),
    required=False,
    help="Directory containing CSV files to validate",
)
@click.option(
    "--db-url",
    type=str,
    default=None,
    help="Database URL to validate directly",
)
@click.option(
    "--config",
    "-c",
    type=click.Path(exists=True),
    required=False,
    help="Optional schema config for relationship validation",
)
@click.option(
    "--limit",
    type=int,
    default=None,
    help="Optional per-table row limit when validating a database",
)
def validate_data_cmd(data_dir: Optional[str], db_url: Optional[str], config: Optional[str],
                      limit: Optional[int]) -> None:
    """
    Validate a folder of CSVs or a live database against a schema.

    (This was unreachable: it shared the name `validate` with the CSV
    profiler below, and the later registration replaced it.)

    Example:

        misata validate-data --data-dir ./generated_data
        misata validate-data --db-url sqlite:///./misata.db --config schema.yaml
    """
    print_banner()

    import pandas as pd

    from misata.validation import validate_data

    if not data_dir and not db_url:
        console.print("[red]Error: Provide --data-dir or --db-url[/red]")
        return

    schema_config = None
    if config:
        import yaml
        with open(config, "r") as f:
            config_dict = yaml.safe_load(f)
        schema_config = SchemaConfig(**config_dict)

    # Load all CSVs
    tables = {}
    if data_dir:
        console.print(f"🔍 Validating data in: [cyan]{data_dir}[/cyan]\\n")
        data_path = Path(data_dir)
        for csv_file in data_path.glob("*.csv"):
            table_name = csv_file.stem
            tables[table_name] = pd.read_csv(csv_file)
            console.print(f"  Loaded {table_name}: {len(tables[table_name]):,} rows")
    else:
        from misata.db import load_tables_from_db
        console.print(f"🔍 Validating data in: [cyan]{db_url}[/cyan]\\n")
        tables = load_tables_from_db(db_url, limit=limit)
        for name, df in tables.items():
            console.print(f"  Loaded {name}: {len(df):,} rows")

    if not tables:
        console.print("[yellow]No CSV files found in directory.[/yellow]")
        return

    console.print()
    report = validate_data(tables, schema_config)
    console.print(report.summary())


@main.command("quality")
@click.option(
    "--data-dir",
    "-d",
    type=click.Path(exists=True),
    required=False,
    help="Directory containing CSV files to analyze",
)
@click.option(
    "--db-url",
    type=str,
    default=None,
    help="Database URL to analyze directly",
)
@click.option(
    "--config",
    "-c",
    type=click.Path(exists=True),
    required=False,
    help="Optional schema config for relationship checks",
)
@click.option(
    "--limit",
    type=int,
    default=None,
    help="Optional per-table row limit when analyzing a database",
)
def quality_cmd(data_dir: Optional[str], db_url: Optional[str], config: Optional[str], limit: Optional[int]) -> None:
    """
    Run data quality checks on CSV files or a database.
    """
    print_banner()

    if not data_dir and not db_url:
        console.print("[red]Error: Provide --data-dir or --db-url[/red]")
        return

    schema_config = None
    if config:
        import yaml
        with open(config, "r") as f:
            config_dict = yaml.safe_load(f)
        schema_config = SchemaConfig(**config_dict)

    import pandas as pd

    from misata.quality import DataQualityChecker

    if data_dir:
        tables = {}
        data_path = Path(data_dir)
        for csv_file in data_path.glob("*.csv"):
            table_name = csv_file.stem
            tables[table_name] = pd.read_csv(csv_file)
            console.print(f"  Loaded {table_name}: {len(tables[table_name]):,} rows")
    else:
        from misata.db import load_tables_from_db
        tables = load_tables_from_db(db_url, limit=limit)
        for name, df in tables.items():
            console.print(f"  Loaded {name}: {len(df):,} rows")

    checker = DataQualityChecker()
    report = checker.check_all(tables, schema_config.relationships if schema_config else [])
    console.print(report.summary())


@main.command("validate")
@click.argument("csv_file", type=click.Path(exists=True))
@click.option("--schema",  "-s", type=click.Path(exists=True), default=None,
              help="misata.yaml (or JSON) schema to check conformance against.")
@click.option("--story",   type=str, default=None,
              help="Plain-English story — parsed to a schema for conformance checking.")
@click.option("--table",   type=str, default=None,
              help="Table name to look up in the schema (defaults to filename stem).")
def validate_cmd(csv_file: str, schema: Optional[str], story: Optional[str], table: Optional[str]) -> None:
    """Profile a CSV file and optionally check it against a schema.

    Examples:

        misata validate customers.csv

        misata validate orders.csv --schema misata.yaml

        misata validate orders.csv --story "A SaaS company with orders table"
    """
    print_banner()
    from misata.validation import validate_csv

    console.print(f"[bold]Validating:[/bold] [cyan]{csv_file}[/cyan]")

    schema_config = None
    if schema:
        try:
            schema_config = load_yaml_schema(schema)
            console.print(f"[dim]Schema loaded from {schema}[/dim]")
        except Exception as e:
            console.print(f"[yellow]Warning: could not load schema: {e}[/yellow]")

    with Progress(SpinnerColumn(), TextColumn("{task.description}"), transient=True) as progress:
        progress.add_task("Profiling …", total=None)
        report = validate_csv(csv_file, schema=schema_config, story=story, table_name=table)

    # Print rich table
    tbl = RichTable(show_header=True, header_style="bold cyan", box=None, padding=(0, 1))
    tbl.add_column("Column",        style="bold", min_width=20)
    tbl.add_column("Type",          style="dim")
    tbl.add_column("Nulls",         justify="right")
    tbl.add_column("Range / Values")
    tbl.add_column("Notes",         style="dim")

    for c in report.columns:
        tbl.add_row(c["name"], c["type"], c["nulls"], c["range"], c["notes"])

    console.print()
    console.print(tbl)
    console.print()

    colour = "green" if report.score >= 90 else "yellow" if report.score >= 70 else "red"
    console.print(f"  Quality score: [{colour}]{report.score}/100[/{colour}]")

    if report.issues:
        console.print(f"  [yellow]{len(report.issues)} issue(s):[/yellow]")
        for issue in report.issues:
            console.print(f"    [yellow]·[/yellow] {issue}")
    else:
        console.print("  [green]No issues found.[/green]")
    console.print()


@main.command("audit")
@click.argument("data_dir", type=click.Path(exists=True))
@click.option("--schema", "-s", type=click.Path(exists=True), default=None,
              help="Optional schema (misata.yaml or SchemaConfig JSON/YAML). "
                   "With it, relationship-level checks run too: FK orphans, "
                   "cross-table causality, roll-up agreement.")
@click.option("--strict", is_flag=True, default=False,
              help="Exit nonzero on ANY finding (default: only high severity). "
                   "Use in CI to gate seed data.")
def audit_cmd(data_dir: str, schema: Optional[str], strict: bool) -> None:
    """Audit a folder of CSVs for the contradictions that make data look fake.

    Works on ANY tabular data, whoever generated it: faker scripts, SDV,
    Mockaroo, a hand-written seed file, or Misata itself. Checks the invariant
    catalog: orders that shipped before they were placed, ages that disagree
    with birth dates, cancelled orders carrying tracking numbers, counts below
    zero, percents above 100, 50% fraud rates, states that are order statuses,
    and (with a schema) FK orphans, child events predating their parents, and
    parent totals that do not equal the sum of their children.

    Examples:

        misata audit ./seed_data/

        misata audit ./seed_data/ --schema misata.yaml --strict
    """
    from pathlib import Path as _Path

    import pandas as pd

    from misata.coherence import coherence_audit, story_audit

    print_banner()
    csvs = sorted(_Path(data_dir).glob("*.csv"))
    if not csvs:
        fail(f"No CSV files found in {data_dir}", EXIT_USAGE)

    tables = {}
    for p in csvs:
        try:
            tables[p.stem] = pd.read_csv(p)
        except Exception as e:
            console.print(f"[yellow]Skipping {p.name}: {e}[/yellow]")
    console.print(f"Auditing [cyan]{len(tables)}[/cyan] table(s): "
                  + ", ".join(f"{k} ({len(v)} rows)" for k, v in tables.items()))

    schema_config = _load_schema(schema) if schema else None

    report = (story_audit(tables, schema_config) if schema_config is not None
              else coherence_audit(tables))
    emit(audit=report.to_dict())

    if report.clean:
        console.print(f"\n[green]✓ {report.summary()}[/green]")
        sys.exit(EXIT_OK)

    tbl = RichTable(show_header=True, header_style="bold cyan", box=None, padding=(0, 1))
    tbl.add_column("Severity", style="bold")
    tbl.add_column("Table")
    tbl.add_column("Column", style="dim")
    tbl.add_column("Finding")
    tbl.add_column("Rows", justify="right")
    sev_style = {"high": "red", "medium": "yellow", "low": "dim"}
    ordered = sorted(report.findings,
                     key=lambda f: {"high": 0, "medium": 1, "low": 2}.get(f.severity, 3))
    for f in ordered:
        if f.repaired:
            continue
        tbl.add_row(f"[{sev_style.get(f.severity, '')}]{f.severity}[/]",
                    f.table, f.column or "", f.message, str(f.rows_affected))
    console.print()
    console.print(tbl)
    console.print(f"\n{report.summary()}")

    has_high = any(f.severity == "high" and not f.repaired for f in report.findings)
    if strict or has_high:
        sys.exit(EXIT_FAILED)


@main.command("attest")
@click.argument("data_dir", type=click.Path(exists=True, file_okay=False))
@click.option("--schema", "-s", "schema_path", type=click.Path(exists=True, dir_okay=False),
              required=True, help="The schema that generated the data (misata.yaml or "
                                  "SchemaConfig JSON/YAML).")
@click.option("--export", "exports", multiple=True, type=click.Choice(["odcs", "openlineage"]),
              help="Also write the invariants as an ODCS data contract "
                   "(datacontract.odcs.yaml, for `datacontract test`) or an OpenLineage "
                   "RunEvent (openlineage.json). Repeatable.")
@click.option("--require-exercised", is_flag=True, default=False,
              help="Fail a bound rule that applies to no row of the data, instead of "
                   "only warning about it.")
def attest_cmd(data_dir: str, schema_path: str, exports: tuple,
               require_exercised: bool) -> None:
    """Attest that a written dataset holds what its schema declared.

    Recomputes every declared invariant (curve totals, rates, shares, ledger
    identities, foreign keys, unique columns) with DuckDB against the files in
    DATA_DIR and pins each file by SHA-256. Writes attestation.intoto.json (an
    in-toto Statement), attestation.dsse.json (unsigned DSSE envelope) and
    verify.py (re-checks everything with only duckdb installed).

    Exit status is 0 when every invariant holds, 1 when one does not, and 2
    when the dataset cannot be attested. Bound domain rules that apply to no
    row are listed as warnings; --require-exercised fails them. With --json
    the envelope's data carries the summary and the full Statement.

    Examples:

        misata attest ./out --schema misata.yaml

        cosign attest-blob --statement ./out/attestation.intoto.json \\
            --bundle ./out/attestation.sigstore.json ./out/orders.parquet
    """
    from misata.attestation import AttestationError, attest, to_odcs, to_openlineage
    from misata.rules.model import RuleError

    schema_config = _load_schema(schema_path)
    try:
        result = attest(data_dir, schema_config, spec_path=schema_path,
                        require_exercised=require_exercised)
    except (AttestationError, RuleError) as exc:
        fail(str(exc), EXIT_USAGE)

    directory = Path(data_dir)
    if "odcs" in exports:
        contract = directory / "datacontract.odcs.yaml"
        contract.write_text(yaml.safe_dump(to_odcs(result, schema_config), sort_keys=False),
                            encoding="utf-8")
        result.files["odcs"] = contract
    if "openlineage" in exports:
        event = directory / "openlineage.json"
        event.write_text(json.dumps(to_openlineage(result), indent=2) + "\n", encoding="utf-8")
        result.files["openlineage"] = event

    style = "green" if result.passed else "red"
    console.print(f"[{style}]{result.summary()}[/{style}]")
    for label in ("odcs", "openlineage"):
        if label in result.files:
            console.print(f"  {label}: [cyan]{result.files[label]}[/cyan]")
    console.print(f"Re-verify with: [bold]python {directory / 'verify.py'}[/bold]")
    emit(attestation=_attestation_data(result), statement=result.statement)
    sys.exit(EXIT_OK if result.passed else EXIT_FAILED)


def _run_check(data_dir: str, rules_path: str, *, require_exercised: bool, attest: bool,
               examples: int) -> Any:
    """``misata.check`` over the folder, stopping with exit 2 when its input cannot be read.

    Unreadable input is a bindings file that cannot be read or does not bind
    known rules (the message names the bindings file), a data file DuckDB
    cannot read (the message names the data file), or a rule whose query
    cannot run on the columns the folder holds.
    """
    import duckdb

    from misata.attestation import AttestationError
    from misata.rules.check import check
    from misata.rules.model import RuleError

    try:
        return check(data_dir, rules_path, require_exercised=require_exercised,
                     attest=attest, examples=examples)
    except (RuleError, AttestationError, OSError, ValueError, duckdb.Error) as exc:
        fail(str(exc), EXIT_USAGE)


@main.command("check")
@click.argument("data_dir", type=click.Path(exists=True, file_okay=False))
@click.option("--rules", "-r", "rules_path", type=click.Path(exists=True, dir_okay=False),
              required=True, help="The rule bindings: a file with 'rules' (each join named "
                                  "by explicit keys) or a misata.yaml that binds rules.")
@click.option("--require-exercised", is_flag=True, default=False,
              help="Fail a rule the data gives no row to check, instead of warning.")
@click.option("--attest", is_flag=True, default=False,
              help="Also write the certificate `misata attest` writes, with verify.py, "
                   "into DATA_DIR.")
@click.option("--examples", type=click.IntRange(min=0), default=5, show_default=True,
              help="Violating rows to show for each failing rule.")
def check_cmd(data_dir: str, rules_path: str, require_exercised: bool, attest: bool,
              examples: int) -> None:
    """Check domain rules against any data folder, whoever wrote it.

    Reads CSV, JSON Lines or Parquet files (or data.duckdb) in DATA_DIR with
    DuckDB and runs every rule the bindings file binds. Prints each rule's
    title, its violations out of the rows it applies to, and a few violating
    rows. A binding naming a table or column the folder lacks is refused. A
    rule that applies to no row is a warning unless --require-exercised, and
    a check where no rule applies to any row fails. Nothing is written into
    DATA_DIR unless --attest is given.

    Exit status is 0 when every rule holds, 1 when one fails or none applies
    to any row, and 2 when the bindings or the data cannot be read or a
    binding names data the folder lacks. With --json the envelope's data
    carries every rule's outcome (and the Statement, with --attest).

    Examples:

        misata check ./exports --rules rules.yaml

        misata check ./exports -r misata.yaml --require-exercised --attest
    """
    report = _run_check(data_dir, rules_path, require_exercised=require_exercised,
                        attest=attest, examples=examples)
    console.print(report.summary(), markup=False, highlight=False, soft_wrap=True,
                  style="green" if report.passed else "red")
    emit(check=report.to_dict())
    if report.attestation is not None:
        emit(statement=report.attestation.statement)
    sys.exit(EXIT_OK if report.passed else EXIT_FAILED)


@main.command("realism")
@click.argument("data_dir", type=click.Path(exists=True))
@click.option("--schema", "-s", type=click.Path(exists=True), default=None,
              help="Optional schema; its relationships drive the fan-out check.")
@click.option("--skip", multiple=True,
              help="Check to leave out (repeatable), e.g. --skip too_clean.")
@click.option("--strict", is_flag=True, default=False,
              help="Exit nonzero on any warning too (default: only on failures).")
def realism_cmd(data_dir: str, schema: Optional[str], skip: tuple, strict: bool) -> None:
    """Scan a folder of CSVs for the statistical tells of generated data.

    Where `misata audit` catches contradictions, this catches shapes real data
    almost never has: amounts spread evenly from min to max, every customer
    with the same number of orders, flat weekday and hour profiles,
    timestamps piled up at midnight, emails unrelated to names, placeholder
    domains, perfectly balanced categories, no nulls anywhere. No real data
    is needed. Works on data from any generator.

    Examples:

        misata realism ./seed_data/

        misata realism ./seed_data/ --skip too_clean --strict
    """
    from pathlib import Path as _Path

    from misata.tells import realism_report

    csvs = sorted(_Path(data_dir).glob("*.csv"))
    if not csvs:
        fail(f"No CSV files found in {data_dir}", EXIT_USAGE)
    tables = {p.stem: pd.read_csv(p) for p in csvs}

    schema_config = None
    if schema:
        schema_config = _load_schema(schema)

    try:
        realism = realism_report(tables, schema_config, skip=skip)
    except ValueError as e:
        fail(str(e), EXIT_USAGE)

    print_banner()
    n = realism.counts()
    console.print(f"Realism score [bold]{realism.score:.2f}[/bold] across "
                  f"{len(realism.checks)} checks: [green]{n['pass']} pass[/green], "
                  f"[yellow]{n['warn']} warn[/yellow], [red]{n['fail']} fail[/red]")
    if realism.tells:
        tbl = RichTable(show_header=True, header_style="bold cyan", box=None, padding=(0, 1))
        for h in ("Status", "Check", "Where", "Finding"):
            tbl.add_column(h)
        style = {"fail": "red", "warn": "yellow"}
        for c in realism.tells:
            where = f"{c.table}.{c.column}" if c.column else c.table
            tbl.add_row(f"[{style[c.status]}]{c.status}[/]", c.check, where, c.message)
        console.print()
        console.print(tbl)
    else:
        console.print("[green]No known synthetic tells found.[/green]")
    emit(realism=realism.to_dict())

    if not realism.passed or (strict and realism.tells):
        sys.exit(EXIT_FAILED)


@main.command("lint")
@click.argument("schema_file", type=click.Path(exists=True))
@click.option("--strict", is_flag=True, default=False,
              help="Exit nonzero on ANY finding, not just errors.")
@click.option("--rows", type=int, default=1000,
              help="Default row count for schemas that omit it (default: 1000).")
def lint_cmd(schema_file: str, strict: bool, rows: int) -> None:
    """Check a schema for infeasible declarations BEFORE generating anything.

    Runs the same feasibility arithmetic generation applies, in milliseconds:
    aggregate targets versus declared bounds, row-count clamps,
    reversed date ranges, unique ranges too small for the row count,
    relationships pointing nowhere, group shares that cannot fit their
    buckets, waterfalls with more movements than rows.

    An error means generation will refuse or knowingly violate a declaration;
    a warning means generation proceeds with a documented sacrifice.

    Examples:

        misata lint misata.yaml

        misata lint schema.json --strict
    """
    from misata.lint import lint_schema

    print_banner()
    try:
        schema_config = _load_schema(schema_file, rows=rows)
    except Exception as e:  # noqa: BLE001 - any loader error means the file is unusable
        fail(f"Schema could not be parsed: {e}", EXIT_USAGE)

    # Lint's whole promise is "will this generate?", so it has to run the check
    # generation runs. It did not, and so it passed schemas `misata generate`
    # rejects outright: the scaffold `misata init` writes had probabilities
    # summing to 0.85, lint called it clean, and generate refused. Whatever
    # stops generation is an error here too, reported the same way.
    from misata.validation import SchemaValidationError, validate_schema

    try:
        validate_schema(schema_config)
    except SchemaValidationError as exc:
        console.print(f"\n[red]{len(exc.issues)} issue(s) would stop "
                      f"generation:[/red]")
        for issue in exc.issues:
            console.print(f"  [red]•[/red] {issue}")
        emit(findings=[{"severity": "error", "where": "schema", "message": str(issue)}
                       for issue in exc.issues])
        sys.exit(EXIT_FAILED)

    findings = lint_schema(schema_config)
    n_tables = len(schema_config.tables)
    console.print(f"Linting [cyan]{schema_config.name}[/cyan] "
                  f"({n_tables} table{'s' if n_tables != 1 else ''})")

    # Feasibility asks whether declarations can all hold. Composition asks a
    # different question: when two of them write the same column, which one
    # writes last. Compatible declarations can still fight over that, and four
    # shipped defects came from exactly it, so lint reports both.
    from misata.composition import find_overlaps
    overlaps = [o for o in find_overlaps(schema_config)
                if "may or may not be what was intended" not in o.note]
    emit(findings=[f.to_dict() for f in findings],
         overlaps=[{"table": o.table, "column": o.column, "earlier": o.earlier,
                    "later": o.later, "note": o.note} for o in overlaps])
    if overlaps:
        console.print(f"\n[yellow]{len(overlaps)} column(s) are written by more "
                      f"than one declaration:[/yellow]")
        for o in overlaps:
            console.print(f"  [yellow]•[/yellow] [bold]{o.table}.{o.column}[/bold]"
                          f" — {o.later} runs after {o.earlier}")
            console.print(f"      [dim]{o.note}[/dim]")

    if not findings:
        if overlaps:
            console.print("\n[green]\u2713 Every declaration is feasible as "
                          "written.[/green] [dim]The overlaps above are not "
                          "errors; check the later pass gives what you "
                          "declared.[/dim]")
        else:
            console.print("\n[green]\u2713 Lint clean: every declaration is "
                          "feasible as written.[/green]")
        sys.exit(EXIT_OK)

    tbl = RichTable(show_header=True, header_style="bold cyan", box=None,
                    padding=(0, 1))
    tbl.add_column("Severity", style="bold")
    tbl.add_column("Where")
    tbl.add_column("Finding")
    sev_style = {"error": "red", "warning": "yellow", "info": "dim"}
    for f in findings:
        tbl.add_row(f"[{sev_style.get(f.severity, '')}]{f.severity}[/]",
                    f.where, f.message)
    console.print()
    console.print(tbl)
    counts = {s: sum(1 for f in findings if f.severity == s)
              for s in ("error", "warning", "info")}
    console.print("\n" + ", ".join(
        f"{v} {k}{'s' if v != 1 else ''}" for k, v in counts.items() if v))

    has_error = counts.get("error", 0) > 0
    if strict or has_error:
        sys.exit(EXIT_FAILED)


@main.command("explain")
@click.argument("schema_file", type=click.Path(exists=True, dir_okay=False))
@click.option("--seed", type=int, default=None, help="Override the schema's seed.")
def explain_cmd(schema_file: str, seed: Optional[int]) -> None:
    """Show what a schema will generate, without generating it.

    Lists each table with its planned row count and approximate memory, the
    declarations and the columns each one writes, curve plans and their
    warnings, and how many invariants an attestation of the output will
    check. Exits 3 with every conflict named when generation would refuse.

    Examples:

        misata explain misata.yaml

        misata explain misata.yaml --json
    """
    from misata.explain import explain
    from misata.feasibility import InfeasibleSchema

    try:
        schema_config = _load_schema(schema_file, seed=seed)
    except Exception as e:  # noqa: BLE001 - any loader error means the file is unusable
        fail(f"Schema could not be parsed: {e}", EXIT_USAGE)
    plan = explain(schema_config)
    console.print(plan.summary(), markup=False, highlight=False)
    emit(explanation=plan.to_dict())
    if not plan.will_generate:
        raise InfeasibleSchema(plan.conflicts)


@main.command("provenance")
@click.argument("data_dir", type=click.Path(exists=True, file_okay=False), required=False)
def provenance_cmd(data_dir: Optional[str]) -> None:
    """Print the data-provenance statement, plus what a folder was made from.

    Answers the questions procurement asks: what real data went in, network
    use at generation time, determinism per (version, schema, seed), the LLM
    boundary and where vocabularies come from. With a folder, adds the
    inputs its attestation records (Misata version, schema hash, seed,
    result), whether ``misata mimic`` fitted it to real rows, and a sha256
    and row count per data file, ready to attach to a data-sharing review.

    Examples:

        misata provenance

        misata provenance ./generated_data/
    """
    import hashlib

    from misata.publish import FITTED_MARKER

    statement = [
        "Real data: generation from a schema reads no rows. The values come from "
        "declarations, format templates and vocabulary pools, not from people. "
        "The exception is misata mimic, which fits to the rows you give it and "
        f"is not anonymous; a folder it wrote carries {FITTED_MARKER}.",
        "Network: none at generation time. The library carries no telemetry.",
        "Determinism: the same Misata version, schema, seed and mode give the "
        "same bytes, asserted in the test suite.",
        "LLM boundary: design time only, opt-in, with your key; it never sees "
        "generated rows.",
        "Vocabularies: curated MIT pools, and Wikidata capsules under CC0 with "
        "the source QID recorded per value.",
        "Full statement: DATA-PROVENANCE.md in the repository.",
    ]
    console.print(f"[bold]Misata {__version__} data provenance[/bold]\n")
    for line in statement:
        console.print(f"  {line}", markup=False, highlight=False)
    if not data_dir:
        emit(provenance={"statement": statement})
        return

    root = Path(data_dir)
    fitted = (root / FITTED_MARKER).is_file()
    if fitted:
        console.print(f"\n[bold red]{root} was fitted to real rows by misata mimic "
                      f"({FITTED_MARKER}).[/bold red] The statement above does not cover "
                      "it: treat it with the same care as its source.")

    attested: Optional[Dict[str, Any]] = None
    statement_file = root / "attestation.intoto.json"
    if statement_file.is_file():
        predicate = json.loads(statement_file.read_text(encoding="utf-8"))["predicate"]
        invariants = predicate.get("invariants") or []
        spec = predicate.get("spec") or {}
        attested = {
            "producer": (predicate.get("producer") or {}).get("uri"),
            "spec": spec.get("name"),
            "spec_sha256": (spec.get("digest") or {}).get("sha256"),
            "seed": predicate.get("seed"),
            "result": predicate.get("result"),
            "invariants_held": sum(1 for i in invariants if i.get("passed")),
            "invariants": len(invariants),
        }
        console.print("\n[bold]Made from[/bold] (attestation.intoto.json)")
        console.print(f"  producer: {attested['producer']}", markup=False, highlight=False)
        if attested["spec"]:
            console.print(f"  schema:   {attested['spec']} sha256 {attested['spec_sha256']}",
                          markup=False, highlight=False)
        console.print(f"  seed:     {attested['seed']}", markup=False, highlight=False)
        console.print(f"  result:   {attested['result']}, {attested['invariants_held']} of "
                      f"{attested['invariants']} invariant(s) held", markup=False, highlight=False)

    suffixes = {".csv", ".parquet", ".jsonl", ".duckdb"}
    files = sorted(p for p in root.rglob("*") if p.is_file() and p.suffix in suffixes)
    manifest: List[Dict[str, Any]] = []
    for path in files:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        rows: Optional[int] = None
        if path.suffix == ".csv":
            with open(path, "rb") as fh:
                rows = sum(1 for _ in fh) - 1
        manifest.append({"path": path.relative_to(root).as_posix(), "sha256": digest,
                         "rows": rows})
    if manifest:
        console.print(f"\n[bold]Files in {data_dir}[/bold]")
        tbl = RichTable(show_header=True, header_style="bold cyan", box=None, padding=(0, 1))
        tbl.add_column("File")
        tbl.add_column("sha256", style="dim")
        tbl.add_column("Rows", justify="right")
        for entry in manifest:
            rows_text = "" if entry["rows"] is None else f"{entry['rows']:,}"
            tbl.add_row(entry["path"], entry["sha256"][:16], rows_text)
        console.print(tbl)
    else:
        console.print(f"\n[yellow]No data files found in {data_dir}[/yellow]")
    emit(provenance={"statement": statement, "fitted": fitted, "attestation": attested,
                     "files": manifest})
