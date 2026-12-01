"""Commands that read schemas from databases and ORMs and seed databases.

``schema``, ``seed``, ``sandbox``, ``synth-import`` and ``prisma-seed``.
"""

from pathlib import Path
from typing import Optional

import click
import pandas as pd
from rich.table import Table as RichTable

from misata._shared import collect_batches
from misata._shared import prune_config_for_skip as _prune_config_for_skip
from misata.cli._common import _load_schema, console, main, print_banner
from misata.codegen import ScriptGenerator


@main.command("schema")
@click.option("--db-url", type=str, default=None, help="Database URL to introspect")
@click.option("--sqlalchemy", type=str, default=None, help="SQLAlchemy target module:object")
@click.option("--output", "-o", type=click.Path(), required=True, help="Output YAML file")
@click.option("--rows", "-n", type=int, default=1000, help="Default row count per table")
def schema_cmd(db_url: Optional[str], sqlalchemy: Optional[str], output: str, rows: int) -> None:
    """
    Generate a Misata schema from a database or SQLAlchemy models.
    """
    print_banner()

    if not db_url and not sqlalchemy:
        console.print("[red]Error: Provide --db-url or --sqlalchemy[/red]")
        return

    if db_url and sqlalchemy:
        console.print("[yellow]Warning: Both provided. Using --db-url.[/yellow]")

    if db_url:
        from misata.introspect import schema_from_db
        schema_config = schema_from_db(db_url, default_rows=rows)
    else:
        from misata.introspect import load_sqlalchemy_target, schema_from_sqlalchemy
        target = load_sqlalchemy_target(sqlalchemy)
        schema_config = schema_from_sqlalchemy(target, default_rows=rows)

    generator = ScriptGenerator(schema_config)
    generator.generate_yaml_config(output)
    console.print(f"[green]✓ Schema saved to: {output}[/green]")


@main.command("synth-import")
@click.option("--namespace", "namespace_path", type=click.Path(exists=True), default=None,
              help="Path to a synth namespace directory (auto-detected: ./synth, then upward).")
@click.option("--out", "out_path", type=click.Path(), default="misata.yaml",
              help="Where to write the translated schema (default: misata.yaml).")
@click.option("--scale", type=float, default=1.0,
              help="Multiply every collection's length by this (default: 1.0).")
@click.option("--seed", type=int, default=42,
              help="Random seed written into the schema (default: 42).")
@click.option("--force", is_flag=True, default=False,
              help="Overwrite the output file if it exists.")
def synth_import_cmd(
    namespace_path: Optional[str],
    out_path: str,
    scale: float,
    seed: int,
    force: bool,
) -> None:
    """Translate a synth namespace into a Misata schema.

    synth stopped receiving commits in September 2024. If you have a namespace
    that still works, this reads it and writes the equivalent misata.yaml,
    listing anything it could not translate rather than guessing at it.

        cd my-project && misata synth-import
        misata synth-import --namespace ./synth --out schema.yaml --scale 100
    """
    from pathlib import Path as _Path

    from misata.synth_import import build_schema_from_synth, find_synth_namespace

    ns = _Path(namespace_path) if namespace_path else find_synth_namespace()
    if ns is None:
        console.print("[red]Error:[/red] no synth namespace found (looked in "
                      "./synth and ./, walking upward). Pass --namespace.")
        raise SystemExit(1)

    target = _Path(out_path)
    if target.exists() and not force:
        console.print(f"[red]Error:[/red] {target} already exists. Pass --force "
                      f"to overwrite it.")
        raise SystemExit(1)

    try:
        schema, report = build_schema_from_synth(ns, scale=scale)
    except ValueError as e:
        console.print(f"[red]Error:[/red] {e}")
        raise SystemExit(1) from None

    schema.seed = seed

    from misata.yaml_schema import save_yaml_schema
    save_yaml_schema(schema, target)

    console.print(f"[green]Wrote[/green] {target}")
    console.print(f"  {report.tables} tables, {report.columns} columns, "
                  f"{report.relationships} relationships")

    for note in report.notes:
        console.print(f"  [yellow]note[/yellow] {note}")
    for item in report.unsupported:
        console.print(f"  [red]not imported[/red] {item}")

    if report.unsupported:
        console.print("\n  Those columns need a declaration you write yourself. "
                      "synth had no way to state most of them either.")


@main.command("prisma-seed")
@click.option("--schema", "schema_path", type=click.Path(exists=True), default=None,
              help="Path to schema.prisma (auto-detected: prisma/schema.prisma, ./schema.prisma).")
@click.option("--out", "out_dir", type=click.Path(), default="seed-data",
              help="Directory to write CSV seed files (default: seed-data/).")
@click.option("--rows", "-n", type=int, default=200,
              help="Row count per model (default: 200).")
@click.option("--seed", type=int, default=42,
              help="Random seed for reproducibility (default: 42).")
@click.option("--force", is_flag=True, default=False,
              help="Overwrite existing CSV files.")
def prisma_seed_cmd(
    schema_path: Optional[str],
    out_dir: str,
    rows: int,
    seed: int,
    force: bool,
) -> None:
    """Generate seed data from a Prisma schema.

    \b
    Reads the schema.prisma your app already maintains and generates CSVs that
    respect it: @relation becomes foreign keys with zero orphans, enums become
    the exact value pools, @id/@unique are honoured, @@id/@@unique become
    composite-uniqueness, and optional fields may be null. Attributes misata
    cannot honour are listed, never guessed at.

    \b
    Examples:
        cd my-app && misata prisma-seed
        misata prisma-seed --schema prisma/schema.prisma --rows 1000
    """
    print_banner()

    from misata.dbt import write_seeds_with_report
    from misata.prisma_import import build_schema_from_prisma, find_prisma_schema

    path = Path(schema_path) if schema_path else find_prisma_schema()
    if path is None:
        console.print("[red]Error:[/red] no schema.prisma found (looked in "
                      "./prisma/ and ./, walking upward). Pass --schema.")
        raise SystemExit(1)
    console.print(f"[dim]📁 Prisma schema:[/dim] [cyan]{path}[/cyan]")

    try:
        schema_config, report = build_schema_from_prisma(
            path.read_text(encoding="utf-8"),
            project_name=path.parent.parent.name or "prisma",
            rows=rows, seed=seed,
        )
    except ValueError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise SystemExit(1) from None

    console.print(f"[dim]{report.summary()}[/dim]")
    for w in report.warnings:
        console.print(f"  [yellow]⚠[/yellow] {w}")

    from misata.simulator import DataSimulator

    console.print(f"\n⚙️  Generating {len(schema_config.tables)} table(s)...")
    sim = DataSimulator(schema_config)
    tables: dict = collect_batches(sim.generate_all())

    out = Path(out_dir)
    written, skipped, _ = write_seeds_with_report(tables, out, force=force)
    console.print()
    for table_name, row_count, p in written:
        console.print(f"  [green]✓[/green] [bold]{table_name}[/bold] — "
                      f"{row_count:,} rows → [cyan]{p}[/cyan]")
    for table_name in skipped:
        console.print(f"  [yellow]⚠[/yellow] [bold]{table_name}[/bold] — "
                      f"skipped (file exists, use --force)")
    if written:
        console.print("\n[bold green]✓ Done.[/bold green] Load the CSVs in your "
                      "seed script, or import them with your database tool.")


@main.command("seed")
@click.argument("db_url", required=False, default=None)
@click.option("--rows", "-n", type=int, default=1000,
              help="Base row count; reference/transaction tables scale from it.")
@click.option("--tables", "table_filter", type=str, default=None,
              help="Comma-separated tables to seed (default: every table).")
@click.option("--skip", "skip_tables", type=str, default=None,
              help="Comma-separated tables to leave untouched (e.g. schema_migrations).")
@click.option("--truncate", is_flag=True, default=False,
              help="Wipe target tables (children first) before seeding.")
@click.option("--append", is_flag=True, default=False,
              help="Leave populated tables as-is; seed only empty tables, "
                   "drawing foreign keys from the existing rows.")
@click.option("--seed", "seed_value", type=int, default=42,
              help="Random seed for reproducibility (default: 42).")
@click.option("--dry-run", is_flag=True, default=False,
              help="Print the plan (tables, insert order, row counts) and exit.")
@click.option("--sql-out", type=click.Path(), default=None,
              help="Export topologically ordered seed.sql script to this path.")
@click.option("--yes", "-y", is_flag=True, default=False,
              help="Skip the confirmation prompt.")
def seed_cmd(
    db_url: Optional[str],
    rows: int,
    table_filter: Optional[str],
    skip_tables: Optional[str],
    truncate: bool,
    append: bool,
    seed_value: int,
    dry_run: bool,
    sql_out: Optional[str],
    yes: bool,
) -> None:
    """Fill a live database with realistic, referentially-intact data.

    \b
    Reads the tables, columns, and foreign keys straight from your database,
    generates data that respects them, inserts parents before children, then
    verifies against the database itself that every foreign key resolves. No
    schema file, no codegen, no ORM: point it at a connection string, or let it
    auto-detect from your .env or local database files.

    \b
    Examples:
        misata seed                                            # auto-detects from .env or local DB
        misata seed postgresql://localhost/myapp_dev
        misata seed postgresql://localhost/myapp_dev --truncate --rows 500
        misata seed postgresql://localhost/myapp_dev --append   # keep existing rows
        misata seed sqlite:///dev.db --skip schema_migrations --dry-run
    """
    print_banner()

    from misata.db import (
        _topological_sort,
        find_database_url,
        mask_db_url,
        seed_database,
        table_row_counts,
        verify_referential_integrity,
    )
    from misata.introspect import schema_from_db

    include = [t.strip() for t in table_filter.split(",")] if table_filter else None
    skip = {t.strip() for t in (skip_tables.split(",") if skip_tables else [])}

    if not db_url:
        detected = find_database_url()
        if detected:
            db_url, source = detected
            console.print(f"[dim]🔌 Auto-detected database from {source}:[/dim] [cyan]{mask_db_url(db_url)}[/cyan]")
        else:
            console.print(
                "[red]Error:[/red] No database URL provided or auto-detected.\n\n"
                "Pass a connection string directly:\n"
                "    misata seed postgresql://localhost/myapp_dev\n"
                "    misata seed sqlite:///dev.db\n\n"
                "Or set DATABASE_URL in your .env file or project environment."
            )
            raise SystemExit(1)
    else:
        console.print(f"[dim]🔌 Reading schema from:[/dim] [cyan]{mask_db_url(db_url)}[/cyan]")
    try:
        config = schema_from_db(db_url, default_rows=rows, include_tables=include)
    except ImportError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise SystemExit(1) from None
    except Exception as exc:
        console.print(f"[red]Could not read the database schema:[/red] {exc}")
        raise SystemExit(1) from None

    if not config.tables:
        console.print("[yellow]No tables found to seed.[/yellow]")
        raise SystemExit(1)

    if skip:
        config, effective_skip = _prune_config_for_skip(config, skip)
        cascaded = effective_skip - skip
        for name in sorted(cascaded):
            console.print(
                f"  [yellow]⚠[/yellow] skipping [bold]{name}[/bold] too — it "
                f"references a table you skipped, so its foreign keys could not "
                f"resolve. (Use [bold]--append[/bold] instead of --skip to keep "
                f"existing rows and reference them.)"
            )
        if not config.tables:
            console.print("[yellow]Nothing left to seed after --skip.[/yellow]")
            raise SystemExit(1)

    if truncate and append:
        console.print("[red]Error:[/red] --truncate and --append are mutually exclusive.")
        raise SystemExit(1)

    order = _topological_sort(config)
    row_plan = {t.name: t.row_count for t in config.tables}
    existing = table_row_counts(db_url, order)
    nonempty = [n for n in order if existing.get(n, 0) > 0]

    # In append mode, already-populated tables are kept as-is and only empty
    # tables are seeded (their children draw FKs from the existing rows).
    def _insert_label(name: str) -> str:
        if append and name in nonempty:
            return "keep"
        return f"{row_plan.get(name, 0):,}"

    plan = RichTable(show_header=True, header_style="bold", box=None)
    plan.add_column("#", style="dim", justify="right")
    plan.add_column("table")
    plan.add_column("existing", justify="right", style="dim")
    plan.add_column("will insert", justify="right")
    for i, name in enumerate(order, 1):
        plan.add_row(str(i), name, f"{existing.get(name, 0):,}", _insert_label(name))
    console.print()
    console.print(plan)
    console.print(
        f"\n[dim]{len(config.tables)} table(s), {len(config.relationships)} "
        f"foreign key(s), inserted parents-first.[/dim]"
    )

    if dry_run:
        if sql_out:
            console.print(f"\n⚙️  Generating data and writing SQL seed script to [cyan]{sql_out}[/cyan]...")
            from misata.export import to_seed_sql
            from misata.simulator import DataSimulator
            config.seed = seed_value
            sim = DataSimulator(config, smart_mode=False, use_llm=False)
            tables_dict: dict = {}
            for t_name, batch in sim.generate_all():
                if t_name in tables_dict:
                    tables_dict[t_name] = pd.concat([tables_dict[t_name], batch], ignore_index=True)
                else:
                    tables_dict[t_name] = batch
            dialect_name = "postgresql" if ("postgres" in db_url.lower()) else "sqlite"
            out_path = to_seed_sql(tables_dict, sql_out, dialect=dialect_name, config=config, truncate=truncate)
            total_rows = sum(len(df) for df in tables_dict.values())
            console.print(f"\n[bold green]✓ Wrote {total_rows:,} rows across {len(tables_dict)} tables to [cyan]{out_path}[/cyan].[/bold green]")
            console.print("[dim]Dry run: nothing was written to the live database.[/dim]")
            return

        if nonempty and not (truncate or append):
            console.print(
                f"\n[yellow]Note:[/yellow] {len(nonempty)} table(s) already have "
                f"rows; a real run needs --truncate (wipe & reseed) or --append "
                f"(keep them, seed only empty tables). "
                f"({', '.join(nonempty[:6])}{'…' if len(nonempty) > 6 else ''})"
            )
        console.print("\n[dim]Dry run: nothing was written.[/dim]")
        return

    if append and not [n for n in order if existing.get(n, 0) == 0]:
        console.print(
            "\n[yellow]Every table already has rows; nothing to append.[/yellow] "
            "Use --truncate to wipe and reseed instead."
        )
        return

    if nonempty and not (truncate or append):
        console.print(
            f"\n[red]These tables already contain data:[/red] "
            f"{', '.join(nonempty)}.\n"
            f"Re-run with [bold]--truncate[/bold] to wipe and reseed them, "
            f"[bold]--append[/bold] to keep them and seed only the empty tables, "
            f"or [bold]--skip {','.join(nonempty)}[/bold] to leave them alone."
        )
        raise SystemExit(1)

    empty_tables = [n for n in order if existing.get(n, 0) == 0]
    total_planned = (
        sum(row_plan.get(n, 0) for n in empty_tables) if append
        else sum(row_plan.values())
    )
    if not yes:
        if append:
            action = f"insert into {len(empty_tables)} empty table(s), keeping existing rows"
        elif truncate:
            action = f"TRUNCATE then insert across {len(config.tables)} table(s)"
        else:
            action = f"insert across {len(config.tables)} table(s)"
        if not click.confirm(
            f"\nAbout to {action} (~{total_planned:,} rows) in this database. Continue?"
        ):
            console.print("[dim]Aborted.[/dim]")
            return

    config.seed = seed_value
    console.print("\n⚙️  Generating and inserting…")
    try:
        # Introspection already supplied the full schema, so generation is
        # purely deterministic — no story to parse, no model to call.
        report = seed_database(
            config, db_url, create=False, truncate=truncate, append=append,
            smart_mode=False, use_llm=False,
        )
    except Exception as exc:
        console.print(f"[red]Seeding failed:[/red] {exc}")
        raise SystemExit(1) from None

    for name in order:
        if append and name in nonempty:
            console.print(f"  [dim]•[/dim] [bold]{name}[/bold] — kept ({existing.get(name, 0):,} existing)")
            continue
        n = report.table_rows.get(name, 0)
        console.print(f"  [green]✓[/green] [bold]{name}[/bold] — {n:,} rows")

    if sql_out:
        from misata.db import load_tables_from_db
        from misata.export import to_seed_sql
        tables_df = load_tables_from_db(db_url, tables=order)
        dialect_name = "postgresql" if ("postgres" in db_url.lower()) else "sqlite"
        out_path = to_seed_sql(tables_df, sql_out, dialect=dialect_name, config=config, truncate=truncate)
        console.print(f"\n  [green]✓[/green] [bold]seed.sql[/bold] — exported to [cyan]{out_path}[/cyan]")

    # The trust step: confirm integrity against the live database, not memory.
    console.print("\n🔎 Verifying foreign keys against the database…")
    integrity = verify_referential_integrity(config, db_url)
    for r in integrity.relationships:
        mark = "[green]✓[/green]" if r.intact else "[red]✗[/red]"
        console.print(f"  {mark} {r.label} — {r.orphans} orphan(s)")
    for note in integrity.skipped:
        console.print(f"  [yellow]?[/yellow] {note}")

    console.print()
    if integrity.verified and integrity.complete:
        console.print(
            f"[bold green]✓ Seeded {report.total_rows:,} rows in "
            f"{report.duration_seconds:.1f}s.[/bold green] All "
            f"{len(integrity.relationships)} foreign key(s) resolve in the database."
        )
    elif integrity.total_orphans:
        console.print(
            f"[bold yellow]Seeded {report.total_rows:,} rows, but "
            f"{integrity.total_orphans} orphaned foreign key(s) remain.[/bold yellow] "
            f"This usually means a relationship the introspector could not see; "
            f"open an issue with your schema."
        )
    else:
        # Rows landed, but the check did not fully run. Say so plainly rather
        # than claiming a verification that never happened.
        checked = len(integrity.relationships)
        console.print(
            f"[bold yellow]Seeded {report.total_rows:,} rows in "
            f"{report.duration_seconds:.1f}s, but the integrity check did not "
            f"fully run.[/bold yellow] {checked} of "
            f"{checked + len(integrity.skipped)} foreign key(s) verified; the "
            f"rest are listed above. The rows are inserted either way, and the "
            f"database enforced its own constraints on the way in."
        )


@main.command("sandbox")
@click.option("--domain", default=None, help="Pre-built domain template (saas, ecommerce, fintech, healthcare).")
@click.option("--story", default=None, help="Plain-English story description.")
@click.option("--config", "-c", "config_path", type=click.Path(exists=True, dir_okay=False), default=None,
              help="Schema file (misata.yaml, JSON or SQL DDL); its row counts and seed are used as declared.")
@click.option("--rows", type=int, default=100, help="Base row count for a domain or story (default: 100).")
@click.option("--seed", "seed_val", type=int, default=None, help="Random seed (default: the schema's, else 42).")
@click.option("--db", "db_path", type=click.Path(), default=".misata/sandbox.db", help="Target SQLite file path.")
@click.option("--sql", "query_sql", default=None, help="Execute a query directly against the created sandbox.")
@click.option("--open", "open_interactive", is_flag=True, default=False, help="Open sqlite3 shell directly.")
def sandbox_cmd(
    domain: Optional[str],
    story: Optional[str],
    config_path: Optional[str],
    rows: int,
    seed_val: Optional[int],
    db_path: str,
    query_sql: Optional[str],
    open_interactive: bool,
) -> None:
    """Create an instant, isolated sandbox database for testing.

    \b
    Spins up a queryable SQLite database pre-seeded with realistic,
    referentially intact tables (0 orphan foreign keys) so you or your AI coding
    agent can test SQL queries, endpoints, or analytics immediately.

    \b
    Examples:
        misata sandbox --domain saas
        misata sandbox -c misata.yaml --db sandbox.db
        misata sandbox --story "a car rental agency with vehicles, bookings, and customers"
        misata sandbox --domain ecommerce --rows 250
        misata sandbox --domain fintech --sql "SELECT * FROM transactions LIMIT 5"
    """
    print_banner()
    import shutil
    import subprocess

    from misata.sandbox import SandboxError, create_sandbox, query_sandbox
    from misata.sqlutil import ReadOnlyViolation

    console.print(f"[dim]⚡ Spinning up sandbox database at [cyan]{db_path}[/cyan]...[/dim]")
    try:
        if config_path:
            box = create_sandbox(schema=_load_schema(config_path), seed=seed_val, path=db_path)
        else:
            box = create_sandbox(domain=domain, story=story, rows=rows,
                                 seed=42 if seed_val is None else seed_val, path=db_path)
    except SandboxError as exc:
        console.print(f"[red]Error creating sandbox:[/red] {exc}")
        raise SystemExit(1) from exc

    table_report = RichTable(show_header=True, header_style="bold", box=None)
    table_report.add_column("table", style="cyan")
    table_report.add_column("rows", justify="right")
    table_report.add_column("columns", style="dim")
    for name, info in box.tables.items():
        shown = ", ".join(info.columns[:5])
        if len(info.columns) > 5:
            shown += f" (+{len(info.columns) - 5} more)"
        table_report.add_row(name, f"{info.rows:,}", shown)

    console.print()
    console.print(table_report)
    integrity = (
        f"Referential integrity verified: 0 orphans across {box.foreign_keys} foreign key(s)."
        if box.integrity_verified else
        "[yellow]Referential integrity could not be verified.[/yellow]"
    )
    console.print(
        f"\n[bold green]✓ Sandbox Ready![/bold green] "
        f"{box.total_rows:,} rows across {len(box.tables)} tables. [dim]{integrity}[/dim]"
    )
    console.print(f"\n[dim]Connection URL:[/dim] [cyan]{box.db_url}[/cyan]")

    if query_sql:
        console.print(f"\n[dim]🔎 Running query:[/dim] [bold]{query_sql}[/bold]\n")
        try:
            result = query_sandbox(query_sql, path=box.path)
        except (ReadOnlyViolation, SandboxError) as exc:
            console.print(f"[red]Query error:[/red] {exc}")
        else:
            q_table = RichTable(show_header=True, header_style="bold", box=None)
            for col in result.columns:
                q_table.add_column(col)
            for row in result.rows:
                q_table.add_row(*[str(row.get(c, "")) for c in result.columns])
            console.print(q_table)
            more = " (truncated)" if result.truncated else ""
            console.print(f"\n[dim]{result.row_count} row(s) returned{more}.[/dim]")

    if open_interactive:
        sqlite_cli = shutil.which("sqlite3")
        if sqlite_cli is None:
            console.print("[yellow]sqlite3 is not on PATH; open the file with any SQLite "
                          f"client:[/yellow] {box.path}")
        else:
            subprocess.run([sqlite_cli, str(box.path)], check=False)  # noqa: S603 - fixed binary, no shell
