"""Commands that generate seeds, fixtures and unit tests for dbt projects.

``dbt-seed``, ``dbt-unit-test``, ``dbt-fixture`` and ``dbt-mutate``.
"""

import json
import sys
from pathlib import Path
from typing import List, Optional

import click
import pandas as pd
from rich.markup import escape
from rich.table import Table as RichTable

from misata._shared import attach_capsule, collect_batches
from misata.cli._common import _load_yaml_config, console, main, print_banner
from misata.cli_output import EXIT_FAILED, EXIT_OK, EXIT_USAGE, emit, fail


@main.command("dbt-seed")
@click.option("--story", "-s", type=str, default=None,
              help="Plain-English story to generate data from.")
@click.option("--config", "-c", type=click.Path(exists=True), default=None,
              help="misata.yaml schema file.")
@click.option("--seeds-dir", type=click.Path(), default=None,
              help="dbt seeds directory (auto-detected from dbt_project.yml, or 'seeds/').")
@click.option("--rows", "-n", type=int, default=1000,
              help="Row count for the primary table (default: 1000).")
@click.option("--seed", type=int, default=42,
              help="Random seed for reproducibility (default: 42).")
@click.option("--force", is_flag=True, default=False,
              help="Overwrite seed CSV files that already exist.")
@click.option("--truncate", is_flag=True, default=False,
              help="With --target-schema: empty the source tables that already have rows "
                   "before inserting. Never implied; without it they are refused.")
@click.option("--schema-yml/--no-schema-yml", "emit_schema_yml", default=True,
              help="Generate a dbt schema.yml with tests (default: on).")
@click.option("--save-misata-yaml/--no-save-misata-yaml", "save_misata", default=True,
              help="Save misata.yaml alongside seeds for reproducibility (default: on).")
@click.option("--locale", type=str, default=None,
              help="Locale for names, addresses, phone formats (e.g. de_DE, pt_BR, ja_JP).")
@click.option("--capsule", type=click.Path(exists=True), default=None,
              help="Capsule JSON whose vocabularies override built-in pools.")
@click.option("--from-project", "from_project", is_flag=True, default=False,
              help="Generate the project's raw tables (seeds and sources) from its own "
                   "contract: target/manifest.json when present, else the properties YAML. "
                   "Models are never generated.")
@click.option("--from-manifest", "from_manifest", type=click.Path(exists=True, dir_okay=False),
              default=None, help="Read the contract from this manifest.json (implies "
                                 "--from-project).")
@click.option("--target-schema", "target_schema", type=str, default=None,
              help="Insert the generated source tables into this schema of --db-url "
                   "instead of writing them as seeds. Populated tables are refused "
                   "unless --truncate.")
@click.option("--db-url", "db_url", type=str, default=None,
              help="DuckDB or Postgres URL that --target-schema writes to "
                   "(duckdb:///warehouse.duckdb, postgresql://...).")
def dbt_seed_cmd(
    story: Optional[str],
    config: Optional[str],
    seeds_dir: Optional[str],
    rows: int,
    seed: int,
    force: bool,
    truncate: bool,
    emit_schema_yml: bool,
    save_misata: bool,
    locale: Optional[str],
    capsule: Optional[str],
    from_project: bool,
    from_manifest: Optional[str],
    target_schema: Optional[str],
    db_url: Optional[str],
) -> None:
    """Generate synthetic data into a dbt seeds/ directory with full integration.

    \b
    Generates CSV seed files, a dbt-compatible schema.yml with tests (unique,
    not_null, relationships), and a misata.yaml for reproducibility. Auto-detects
    your dbt project's seed-paths from dbt_project.yml.

    \b
    Features:
      • Auto-generates _misata_seeds.yml with dbt tests
      • Auto-detects dbt project and seed-paths
      • Warns when seed files exceed dbt size recommendations
      • Saves misata.yaml for one-command reproducibility

    \b
    Inside a dbt project, --from-project generates the raw tables the project
    declares (seeds, and the tables under sources:) so its own tests pass.
    A source table is written as a seed configured to load where the source
    reads it, or inserted into --target-schema of --db-url.

    \b
    Examples:
        misata dbt-seed --from-project
        misata dbt-seed --from-project --target-schema raw --db-url duckdb:///dev.duckdb
        misata dbt-seed -s "A SaaS company with 1k users, 20% churn"
        misata dbt-seed --config misata.yaml --rows 5000
        misata dbt-seed -s "Fintech with fraud" --locale en_US --force
        misata dbt-seed -s "Ecommerce" --no-schema-yml --seeds-dir my_seeds/
    """
    print_banner()
    from_project = from_project or from_manifest is not None
    _check_target_schema(target_schema, db_url, from_project)

    from misata.dbt import (
        detect_dbt_project,
        generate_dbt_schema_yml,
        write_seeds_with_report,
    )
    from misata.yaml_schema import save_yaml_schema

    # ── Auto-detect dbt project ──────────────────────────────────────────
    dbt_project = detect_dbt_project()
    if dbt_project:
        console.print(
            f"[dim]📁 Detected dbt project:[/dim] "
            f"[cyan]{dbt_project.project_name}[/cyan] "
            f"[dim]at {dbt_project.project_root}[/dim]"
        )

    # Resolve seeds directory: explicit flag > dbt_project.yml > default
    if seeds_dir is not None:
        seeds_path = Path(seeds_dir)
    elif dbt_project:
        seeds_path = dbt_project.seeds_dir_abs
        console.print(f"[dim]   Using seed-paths from dbt_project.yml: {seeds_path}[/dim]")
    else:
        seeds_path = Path("seeds")

    seeds_path.mkdir(parents=True, exist_ok=True)

    # ── Build schema ─────────────────────────────────────────────────────
    if not from_project and not story and not config:
        # Auto-detect misata.yaml, then fall back to the dbt project's own contract
        if Path("misata.yaml").exists():
            config = "misata.yaml"
            console.print("[dim]Auto-detected misata.yaml[/dim]")
        elif dbt_project:
            from_project = True
        else:
            console.print("[red]Error:[/red] provide --story or --config (or create misata.yaml)")
            raise SystemExit(1)

    if from_project:
        if story or config:
            fail("--from-project cannot be combined with --story/--config", EXIT_USAGE)
        _seed_project(
            dbt_project, seeds_path, rows=rows, seed=seed, force=force, truncate=truncate,
            manifest=Path(from_manifest) if from_manifest else None,
            target_schema=target_schema, db_url=db_url, locale=locale, capsule=capsule,
        )
        return
    if config:
        schema_config = _load_yaml_config(config, rows=rows, seed=seed)
        console.print(f"[dim]Schema loaded from {config}[/dim]")
    else:
        from misata.story_parser import StoryParser
        schema_config = StoryParser().parse(story, default_rows=rows)
        schema_config.seed = seed
        console.print(
            f"[dim]Parsed domain:[/dim] [cyan]{schema_config.domain or 'generic'}[/cyan] "
            f"[dim]({len(schema_config.tables)} tables)[/dim]"
        )

    _apply_locale_and_capsule(schema_config, locale, capsule)

    # ── Generate data ────────────────────────────────────────────────────
    from misata.simulator import DataSimulator

    console.print(f"\n⚙️  Generating {len(schema_config.tables)} table(s)...")

    sim = DataSimulator(schema_config)
    tables: dict = collect_batches(sim.generate_all())

    # ── Write seeds with size intelligence ───────────────────────────────
    written, skipped, size_reports = write_seeds_with_report(
        tables, seeds_path, force=force,
    )

    console.print()
    total_rows = sum(row_count for _, row_count, _ in written)
    _print_size_reports(written, skipped, size_reports)

    # ── Generate schema.yml ──────────────────────────────────────────────
    if emit_schema_yml and written:
        schema_yml_content = generate_dbt_schema_yml(
            schema_config, tables, resource_type="seeds",
        )
        schema_yml_path = seeds_path / "_misata_seeds.yml"
        schema_yml_path.write_text(schema_yml_content, encoding="utf-8")
        console.print(
            f"\n  [green]✓[/green] [bold]_misata_seeds.yml[/bold] — "
            f"dbt tests generated → [cyan]{schema_yml_path}[/cyan]"
        )

    # ── Save misata.yaml for reproducibility ─────────────────────────────
    if save_misata and written:
        misata_yaml_path = seeds_path / "misata.yaml"
        save_yaml_schema(schema_config, misata_yaml_path)
        console.print(
            f"  [green]✓[/green] [bold]misata.yaml[/bold] — "
            f"schema saved for reproducibility → [cyan]{misata_yaml_path}[/cyan]"
        )

    # ── Next steps ───────────────────────────────────────────────────────
    if written:
        console.print(
            f"\n[bold green]✓ Done![/bold green] "
            f"{len(written)} table(s), {total_rows:,} rows total."
        )
        console.print("\n[dim]Next steps:[/dim]")
        console.print("  [cyan]1.[/cyan] dbt seed")
        console.print("  [cyan]2.[/cyan] dbt run")
        console.print("  [cyan]3.[/cyan] dbt test")
        if any(r.exceeds_recommended for r in size_reports):
            console.print(
                "\n[dim]💡 Tip: For large datasets, declare the tables under "
                "sources: and run [bold]misata dbt-seed --from-project "
                "--target-schema ...[/bold] to load them into the warehouse.[/dim]"
            )


def _check_target_schema(target_schema: Optional[str], db_url: Optional[str],
                         from_project: bool) -> None:
    if target_schema and not from_project:
        fail("--target-schema writes a dbt project's sources; use it with --from-project.",
             EXIT_USAGE)
    if target_schema and not db_url:
        fail("--target-schema needs --db-url naming the database the sources read from.",
             EXIT_USAGE)


def _apply_locale_and_capsule(schema_config, locale: Optional[str],
                              capsule: Optional[str]) -> None:
    if locale:
        from misata.schema import RealismConfig
        if schema_config.realism is None:
            object.__setattr__(schema_config, "realism", RealismConfig())
        object.__setattr__(schema_config.realism, "locale", locale)
        console.print(f"[dim]Locale:[/dim] [cyan]{locale}[/cyan]")
    if capsule:
        attach_capsule(schema_config, capsule)
        console.print(f"[dim]Capsule:[/dim] [cyan]{capsule}[/cyan]")


def _print_size_reports(written, skipped, size_reports) -> None:
    for table_name, row_count, path in written:
        size_info = next((r for r in size_reports if r.table_name == table_name), None)
        size_str = f" ({size_info.file_size_human})" if size_info else ""
        console.print(f"  [green]✓[/green] [bold]{table_name}[/bold] — "
                      f"{row_count:,} rows{size_str} → [cyan]{path}[/cyan]")
    for table_name in skipped:
        console.print(f"  [yellow]⚠[/yellow] [bold]{table_name}[/bold] — "
                      f"skipped (file exists, use --force to overwrite)")
    for report in size_reports:
        if report.exceeds_hard_limit:
            console.print(f"\n  [red]⛔ {report.table_name}:[/red] {report.recommendation}")
        elif report.exceeds_recommended:
            console.print(f"\n  [yellow]⚠️  {report.table_name}:[/yellow] {report.recommendation}")


def _seed_project(project, seeds_path: Path, *, rows: int, seed: int, force: bool,
                  truncate: bool,
                  manifest: Optional[Path], target_schema: Optional[str],
                  db_url: Optional[str], locale: Optional[str],
                  capsule: Optional[str]) -> None:
    """Generate a dbt project's raw tables from its contract and put them where it reads them."""
    from dataclasses import asdict

    from misata.dbt import write_seeds_with_report
    from misata.dbt.contract import ManifestError, apply_date_only_columns, read_project
    from misata.dbt.placement import (
        remove_source_seed_config, write_source_seed_config, write_tables_to_schema,
    )
    from misata.exceptions import ConfigurationError
    from misata.simulator import DataSimulator

    try:
        schema_config, report = read_project(
            project.project_root if project else None, rows=rows, seed=seed, manifest=manifest)
    except (FileNotFoundError, ValueError, ManifestError) as exc:
        fail(str(exc), EXIT_USAGE)
    console.print(f"[dim]Schema built from the dbt project's own contract:[/dim]\n"
                  f"[dim]{escape(report.summary())}[/dim]")
    _apply_locale_and_capsule(schema_config, locale, capsule)
    tables: dict = collect_batches(DataSimulator(schema_config).generate_all())
    apply_date_only_columns(tables, report)

    sources = [t for t in tables if t in report.placements]
    loaded: dict = {}
    if target_schema:
        try:
            loaded = write_tables_to_schema({t: tables[t] for t in sources}, str(db_url),
                                            target_schema, report, schema_config,
                                            replace=truncate)
        except ConfigurationError as exc:
            fail(str(exc), EXIT_FAILED)
        for relation, count in loaded.items():
            console.print(f"  [green]✓[/green] [bold]{relation}[/bold] — {count:,} rows")
        for table in sources:
            where = report.placements[table]
            if where.schema != target_schema:
                console.print(f"  [yellow]⚠[/yellow] source('{where.source_name}', "
                              f"'{where.name}') reads schema {where.schema!r}, not "
                              f"{target_schema!r}")
        tables = {t: df for t, df in tables.items() if t not in report.placements}
    written, skipped, size_reports = write_seeds_with_report(tables, seeds_path, force=force)
    _print_size_reports(written, skipped, size_reports)
    if target_schema:
        for stale in remove_source_seed_config(seeds_path, project):
            console.print(f"  [green]✓[/green] removed {stale}, left by a seeds run")
    placement = write_source_seed_config(report, [] if target_schema else sources,
                                         seeds_path, project)
    for path in (placement.properties, placement.macro):
        if path is not None:
            console.print(f"  [green]✓[/green] {path}")
    for note in placement.notes:
        console.print(f"  [yellow]⚠[/yellow] {note}")
    emit(source=report.source, tables=sorted(report.targets),
         seeds=[str(p) for _, _, p in written], loaded=loaded,
         placements={t: asdict(p) for t, p in report.placements.items()},
         untranslated=[asdict(u) for u in report.untranslated], warnings=report.warnings)
    steps = "dbt build" if target_schema else "dbt seed, then dbt build"
    console.print(f"\n[bold green]✓ Done.[/bold green] Next: [cyan]{steps}[/cyan]")


@main.command("dbt-unit-test")
@click.option("--select", "model_name", type=str, default=None,
              help="Model to generate a unit test for. Omit with --coverage.")
@click.option("--coverage", "show_coverage", is_flag=True, default=False,
              help="List models and whether they already have a unit test.")
@click.option("--project-dir", type=click.Path(exists=True), default=None,
              help="dbt project directory (default: search upward from here).")
@click.option("--rows", "-n", type=int, default=5,
              help="Rows per mocked input. Small is correct for unit tests (default: 5).")
@click.option("--seed", "seed_value", type=int, default=42,
              help="Random seed; the same seed reproduces the same fixtures.")
@click.option("--write/--dry-run", default=False,
              help="Write the files. Default is a dry run that prints them.")
@click.option("--force", is_flag=True, default=False,
              help="Overwrite existing fixture files.")
def dbt_unit_test_cmd(
    model_name: Optional[str],
    show_coverage: bool,
    project_dir: Optional[str],
    rows: int,
    seed_value: int,
    write: bool,
    force: bool,
) -> None:
    """Generate dbt unit test fixtures from your project's own manifest.

    \b
    Reads target/manifest.json, so the inputs are real: every ref and source the
    model depends on is declared (dbt fails compilation otherwise), columns and
    types come from your schema.yml, and foreign keys come from your own
    relationships tests. All inputs are generated in one pass, so the keys
    across the fixtures resolve and the model's joins actually produce rows.

    \b
    The `expect` block is emitted with your model's real column names but the
    values are left to you: knowing the correct output means knowing what the
    SQL should do, and a fixture that asserts the wrong answer is worse than
    none.

    \b
    Examples:
        misata dbt-unit-test --coverage
        misata dbt-unit-test --select customer_orders
        misata dbt-unit-test --select customer_orders --write
    """
    print_banner()

    from misata.dbt_unit import (
        ManifestError,
        build_plan,
        coverage,
        find_manifest,
        fixture_csv,
        generate_fixtures,
        load_catalog,
        load_manifest,
        render_unit_test_yaml,
    )

    try:
        manifest_path = find_manifest(Path(project_dir) if project_dir else None)
        manifest = load_manifest(manifest_path)
        catalog = load_catalog(manifest_path)
    except ManifestError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise SystemExit(1) from None

    root = manifest_path.parent.parent
    console.print(f"[dim]📁 Manifest:[/dim] [cyan]{manifest_path}[/cyan]")
    if catalog:
        console.print(
            "[dim]📖 Using target/catalog.json for the real column list "
            "and types.[/dim]"
        )

    if show_coverage:
        rowsc = coverage(manifest)
        tbl = RichTable(show_header=True, header_style="bold", box=None)
        tbl.add_column("model")
        tbl.add_column("unit test", justify="center")
        tbl.add_column("inputs", justify="right")
        tbl.add_column("columns documented", justify="center")
        for r in rowsc:
            tbl.add_row(
                r.name,
                "[green]yes[/green]" if r.has_unit_test else "[red]no[/red]",
                str(r.upstream_count),
                "yes" if r.documented else "[yellow]no[/yellow]",
            )
        console.print()
        console.print(tbl)
        covered = sum(1 for r in rowsc if r.has_unit_test)
        ready = [r for r in rowsc if not r.has_unit_test and r.documented and r.upstream_count]
        console.print(
            f"\n[dim]{covered}/{len(rowsc)} models have a unit test. "
            f"{len(ready)} are ready to generate one.[/dim]"
        )
        if ready:
            console.print(
                f"[dim]Start with:[/dim] misata dbt-unit-test --select {ready[0].name}"
            )
        return

    if not model_name:
        console.print("[red]Error:[/red] pass --select MODEL, or --coverage to see options.")
        raise SystemExit(1)

    try:
        plan = build_plan(manifest, model_name, rows=rows, catalog=catalog)
    except ManifestError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise SystemExit(1) from None

    if not plan.skipped:
        fixtures = generate_fixtures(plan, seed=seed_value)
    for warning in plan.warnings:
        console.print(f"  [yellow]⚠[/yellow] {escape(warning)}")

    if plan.skipped:
        console.print(f"\n[yellow]Cannot generate:[/yellow] {plan.skipped}")
        raise SystemExit(1)

    if plan.has_existing_test:
        console.print(
            f"  [dim]Note: {model_name} already has a unit test. "
            f"This adds another rather than replacing it.[/dim]"
        )

    yaml_text = render_unit_test_yaml(plan)

    console.print(f"\n[bold]{model_name}[/bold] — {len(plan.inputs)} input(s):")
    for inp in plan.inputs:
        marker = "[green]✓[/green]" if inp.documented else "[yellow]⚠[/yellow]"
        fk_note = ""
        if inp.foreign_keys:
            fk_note = " [dim](" + ", ".join(
                f"{c} → {pc}" for c, _, pc in inp.foreign_keys
            ) + ")[/dim]"
        console.print(f"  {marker} {inp.ref_expr} — {len(inp.columns)} column(s){fk_note}")

    fixture_dir = root / "tests" / "fixtures"
    yaml_path = root / "models" / f"_misata_unit_test_{model_name}.yml"

    if not write:
        console.print("\n[dim]── " + str(yaml_path.relative_to(root)) + " ──[/dim]")
        console.print(yaml_text)
        for name, df in fixtures.items():
            console.print(f"[dim]── tests/fixtures/{name}.csv ──[/dim]")
            cols = next((i.columns for i in plan.inputs if i.fixture_name == name), None)
            console.print(fixture_csv(df, cols))
        console.print("[dim]Dry run: nothing written. Re-run with --write.[/dim]")
        return

    _write_unit_test(root, fixture_dir, yaml_path, yaml_text, fixtures, plan, force)


def _write_unit_test(root: Path, fixture_dir: Path, yaml_path: Path, yaml_text: str,
                     fixtures: dict, plan, force: bool) -> None:
    from misata.dbt_unit import fixture_csv

    fixture_dir.mkdir(parents=True, exist_ok=True)
    yaml_path.parent.mkdir(parents=True, exist_ok=True)

    written: List[str] = []
    skipped: List[str] = []
    for name, df in fixtures.items():
        target = fixture_dir / f"{name}.csv"
        if target.exists() and not force:
            skipped.append(str(target.relative_to(root)))
            continue
        cols = next((i.columns for i in plan.inputs if i.fixture_name == name), None)
        target.write_text(fixture_csv(df, cols), encoding="utf-8")
        written.append(str(target.relative_to(root)))

    if yaml_path.exists() and not force:
        skipped.append(str(yaml_path.relative_to(root)))
    else:
        yaml_path.write_text(yaml_text, encoding="utf-8")
        written.append(str(yaml_path.relative_to(root)))

    console.print()
    for w in written:
        console.print(f"  [green]✓[/green] {w}")
    for s in skipped:
        console.print(f"  [yellow]⚠[/yellow] {s} — exists, use --force")

    if written:
        console.print(
            f"\n[bold green]✓ Done.[/bold green] Fill in the [bold]expect[/bold] rows "
            f"in {yaml_path.name}, then run:\n"
            f"  [cyan]dbt build[/cyan]   [dim](once, if the upstream models are not "
            f"in the warehouse yet)[/dim]\n"
            f"  [cyan]dbt test --select test_type:unit[/cyan]"
        )


@main.command("dbt-fixture")
@click.option("--story", "-s", type=str, default=None,
              help="Plain-English story to generate data from.")
@click.option("--config", "-c", type=click.Path(exists=True), default=None,
              help="misata.yaml schema file.")
@click.option("--output-dir", "-o", type=click.Path(), default=None,
              help="Output directory for fixtures (auto-detected from dbt project, or tests/fixtures/).")
@click.option("--rows", "-n", type=int, default=50,
              help="Max rows per fixture (default: 50 — unit tests should be small).")
@click.option("--seed", type=int, default=42,
              help="Random seed for reproducibility (default: 42).")
@click.option("--tables", "-t", type=str, default=None,
              help="Comma-separated list of tables to generate fixtures for (default: all).")
@click.option("--locale", type=str, default=None,
              help="Locale for names, addresses, phone formats (e.g. de_DE, pt_BR).")
def dbt_fixture_cmd(
    story: Optional[str],
    config: Optional[str],
    output_dir: Optional[str],
    rows: int,
    seed: int,
    tables: Optional[str],
    locale: Optional[str],
) -> None:
    """Generate dbt 1.8+ unit test fixture CSVs from a story or schema.

    \b
    Creates small, focused CSV files designed for dbt unit tests, plus an
    example YAML file showing how to wire them into your dbt project.

    \b
    Features:
      • Generates small fixtures (default 50 rows) — perfect for unit tests
      • Auto-detects dbt project's test-paths
      • Produces _unit_tests_example.yml with ready-to-copy dbt unit test blocks
      • Preserves FK integrity across fixture files

    \b
    Examples:
        misata dbt-fixture -s "Ecommerce with 500 orders, 5% returns"
        misata dbt-fixture --config misata.yaml --tables orders,customers
        misata dbt-fixture -s "SaaS with churn" --rows 30 -o tests/fixtures/
    """
    print_banner()

    from misata.dbt import detect_dbt_project, generate_dbt_fixtures

    # ── Auto-detect dbt project ──────────────────────────────────────────
    dbt_project = detect_dbt_project()
    if dbt_project:
        console.print(
            f"[dim]📁 Detected dbt project:[/dim] "
            f"[cyan]{dbt_project.project_name}[/cyan]"
        )

    # Resolve output directory
    if output_dir is not None:
        fixtures_path = Path(output_dir)
    elif dbt_project:
        fixtures_path = dbt_project.fixtures_dir
        console.print(f"[dim]   Using test-paths from dbt_project.yml: {fixtures_path}[/dim]")
    else:
        fixtures_path = Path("tests") / "fixtures"

    # ── Build schema ─────────────────────────────────────────────────────
    if not story and not config:
        if Path("misata.yaml").exists():
            config = "misata.yaml"
            console.print("[dim]Auto-detected misata.yaml[/dim]")
        else:
            console.print("[red]Error:[/red] provide --story or --config (or create misata.yaml)")
            raise SystemExit(1)

    if config:
        schema_config = _load_yaml_config(config, rows=rows, seed=seed)
        console.print(f"[dim]Schema loaded from {config}[/dim]")
    else:
        from misata.story_parser import StoryParser
        schema_config = StoryParser().parse(story, default_rows=rows)
        schema_config.seed = seed
        console.print(
            f"[dim]Parsed domain:[/dim] [cyan]{schema_config.domain or 'generic'}[/cyan]"
        )

    # Apply locale
    if locale:
        from misata.schema import RealismConfig
        if schema_config.realism is None:
            object.__setattr__(schema_config, "realism", RealismConfig())
        object.__setattr__(schema_config.realism, "locale", locale)

    # Parse table filter
    table_filter = None
    if tables:
        table_filter = [t.strip() for t in tables.split(",")]

    # ── Generate data ────────────────────────────────────────────────────
    from misata.simulator import DataSimulator

    console.print(f"\n⚙️  Generating {len(schema_config.tables)} table(s) for fixtures...")

    sim = DataSimulator(schema_config)
    all_tables: dict = {}
    for name, batch in sim.generate_all():
        if name in all_tables:
            all_tables[name] = pd.concat([all_tables[name], batch], ignore_index=True)
        else:
            all_tables[name] = batch

    # ── Generate fixtures ────────────────────────────────────────────────
    result = generate_dbt_fixtures(
        schema_config,
        all_tables,
        fixtures_path,
        max_rows=rows,
        table_filter=table_filter,
    )

    console.print()
    for table_name, row_count, path in result.fixtures_written:
        console.print(
            f"  [green]✓[/green] [bold]{table_name}_fixture[/bold] — "
            f"{row_count} rows → [cyan]{path}[/cyan]"
        )

    if result.unit_tests_yml_path:
        console.print(
            f"\n  [green]✓[/green] [bold]_unit_tests_example.yml[/bold] — "
            f"example unit test definitions → [cyan]{result.unit_tests_yml_path}[/cyan]"
        )

    console.print(
        f"\n[bold green]✓ Done![/bold green] "
        f"{len(result.fixtures_written)} fixture(s) generated."
    )
    console.print("\n[dim]Next steps:[/dim]")
    console.print("  [cyan]1.[/cyan] Copy unit test blocks from _unit_tests_example.yml")
    console.print("      into your models/schema.yml")
    console.print("  [cyan]2.[/cyan] Create the expected output fixtures (_expected.csv)")
    console.print("  [cyan]3.[/cyan] dbt test --select test_type:unit")


@main.command("dbt-mutate")
@click.option("--select", "model_names", type=str, default=None,
              help="Comma-separated models to mutate. Default: every model.")
@click.option("--project-dir", type=click.Path(exists=True), default=None,
              help="dbt project directory (default: search upward from here).")
@click.option("--profiles-dir", type=click.Path(exists=True), default=None,
              help="Passed through to dbt.")
@click.option("--target", type=str, default=None, help="dbt target to use.")
@click.option("--rule", "rule_keys", type=str, default=None,
              help="Comma-separated rule keys to run. Default: all five.")
@click.option("--report-json", "json_out", type=click.Path(), default=None,
              help="Write the full report as JSON to this file.")
@click.option("--fail-under", type=float, default=None,
              help="Exit non-zero when the score is below this percentage (for CI).")
@click.option("--dbt-bin", type=str, default=None,
              help="Path to the dbt executable (default: the one beside this interpreter).")
def dbt_mutate_cmd(
    model_names: Optional[str],
    project_dir: Optional[str],
    profiles_dir: Optional[str],
    target: Optional[str],
    rule_keys: Optional[str],
    json_out: Optional[str],
    fail_under: Optional[float],
    dbt_bin: Optional[str],
) -> None:
    """Measure whether your data can tell correct SQL from plausible wrong SQL.

    \b
    Line coverage means nothing for a data pipeline: the SQL always runs. The
    real question is whether the rows you test with could reveal an error. This
    rewrites each model with a plausible mistake, rebuilds it, and checks
    whether the output actually changes.

    \b
    A mutation whose output is IDENTICAL is "survived": your data is blind to
    that whole class of error, however many tests are green. A mutation that
    changes the output is "caught".

    \b
    Your model files are restored after every mutation, including on failure.

    \b
      misata dbt-mutate --select customers
      misata dbt-mutate --report-json report.json --fail-under 60
    """
    from misata.dbt_unit import ManifestError, find_manifest, load_manifest
    from misata.mutate import (
        RULES,
        RULES_BY_KEY,
        DbtRunner,
        MutationReport,
        model_sql_path,
        mutate_model,
    )

    print_banner()
    try:
        manifest_path = find_manifest(Path(project_dir) if project_dir else None)
        manifest = load_manifest(manifest_path)
    except ManifestError as exc:
        fail(str(exc), EXIT_USAGE)

    root = manifest_path.parent.parent
    project = manifest.get("metadata", {}).get("project_name")
    all_models = [
        n for n in manifest.get("nodes", {}).values()
        if n.get("resource_type") == "model"
    ]
    wanted = [m.strip() for m in model_names.split(",")] if model_names else None
    if wanted:
        # An explicitly named model is mutated wherever it lives, including in
        # an installed package: testing a package you depend on is a real use.
        selected = [(n["name"], n) for n in all_models if n["name"] in wanted]
        missing = sorted(set(wanted) - {name for name, _ in selected})
        if missing:
            console.print(f"[yellow]Not found: {', '.join(missing)}[/yellow]")
    else:
        # Unqualified runs stay in your own project, so a bare `dbt-mutate`
        # never spends an hour rebuilding somebody else's package.
        selected = [(n["name"], n) for n in all_models
                    if n.get("package_name") == project]
    if not selected:
        fail("No matching models in this project.", EXIT_USAGE)

    rules = RULES
    if rule_keys:
        keys = [k.strip() for k in rule_keys.split(",")]
        unknown = [k for k in keys if k not in RULES_BY_KEY]
        if unknown:
            fail(f"Unknown rule(s): {', '.join(unknown)}. "
                 f"Available: {', '.join(RULES_BY_KEY)}", EXIT_USAGE)
        rules = [RULES_BY_KEY[k] for k in keys]

    runner = DbtRunner(
        project_dir=root,
        profiles_dir=Path(profiles_dir) if profiles_dir else None,
        target=target,
        dbt_bin=dbt_bin,
    )

    console.print(f"[dim]Mutating {len(selected)} model(s) with "
                  f"{len(rules)} rule(s). Each mutation rebuilds the model, "
                  f"so this is slow by nature.[/dim]\n")

    report = MutationReport()
    for name, node in sorted(selected):
        path = model_sql_path(root, node)
        if path is None:
            continue
        mr = mutate_model(runner, name, path, rules=rules)
        report.models.append(mr)
        if mr.baseline_error:
            console.print(f"  [yellow]skip[/yellow] {name}: {mr.baseline_error}")
            continue
        if mr.total == 0:
            console.print(f"  [dim]{name}: no rule applies[/dim]")
            continue
        colour = "green" if mr.caught == mr.total else "yellow"
        console.print(f"  [{colour}]{mr.caught}/{mr.total}[/{colour}] {name}")
        for r in mr.survived:
            console.print(f"       [yellow]survived[/yellow]  {r.rule.label}")
            console.print(f"                 {r.rule.why}")

    console.print()
    if report.total == 0:
        console.print("[yellow]No mutations were applicable. Nothing measured.[/yellow]")
        emit(mutation=report.to_dict())
        sys.exit(EXIT_OK)

    console.print(f"  [bold]Mutation coverage: {report.caught}/{report.total} "
                  f"({report.score:.0f}%)[/bold]")
    blind = report.total - report.caught
    if blind:
        console.print(f"  {blind} mutation(s) survived: your data cannot "
                      f"distinguish those errors from correct code.")
        console.print("  [dim]A survived mutation is a question, not a verdict. "
                      "Some are genuinely equivalent.[/dim]")

    if json_out:
        Path(json_out).write_text(json.dumps(report.to_dict(), indent=2))
        console.print(f"  [dim]report written to {json_out}[/dim]")
    emit(mutation=report.to_dict())

    if fail_under is not None and report.score < fail_under:
        fail(f"Score {report.score:.0f}% is below --fail-under {fail_under:.0f}%.",
             EXIT_FAILED)


@main.command("dbt-known-answer")
@click.option("--config", "-c", "config", type=click.Path(exists=True, dir_okay=False),
              required=True, help="The schema the data is generated from (misata.yaml).")
@click.option("--declaration", required=True,
              help="The outcome curve, rate curve or group share, named by the column it "
                   "writes: table.column, or kind:table.column.")
@click.option("--model", required=True, help="The dbt model whose output is checked.")
@click.option("--column", required=True,
              help="The model column holding the measure: a total, or a rate.")
@click.option("--grain", type=click.Choice(["day", "week", "month", "quarter", "year"]),
              default=None, help="Period of the answer key (default: the declaration's own). "
                                 "Totals sum into a coarser grain of whole periods.")
@click.option("--period-column", default=None,
              help="The model column holding the period (default: the grain, e.g. month).")
@click.option("--group-column", default=None,
              help="For group shares, the model column holding the group (default: the "
                   "declaration's group column).")
@click.option("--name", default=None,
              help="Seed name (default: known_<model>_<column>). The test is assert_<name>.")
@click.option("--tolerance", type=float, default=None,
              help="Largest difference allowed per row (default: half a unit of the "
                   "measure's decimals; one row for a rate).")
@click.option("--project-dir", type=click.Path(exists=True, file_okay=False), default=None,
              help="dbt project directory (default: search upward from here).")
@click.option("--force", is_flag=True, default=False,
              help="Replace a seed or test at the same path that Misata did not write.")
def dbt_known_answer_cmd(config: str, declaration: str, model: str, column: str,
                         grain: Optional[str], period_column: Optional[str],
                         group_column: Optional[str], name: Optional[str],
                         tolerance: Optional[float], project_dir: Optional[str],
                         force: bool) -> None:
    """Write a known-answer seed and test for a dbt model from a declaration.

    \b
    The seed holds what the declaration says the model must produce, per
    period: an outcome curve's totals, a group share's split of them, or a
    rate curve's rates. The singular test returns every period where the
    model disagrees. Regenerate both after changing the declaration; files
    this command wrote are rewritten.

    \b
    Examples:
        misata dbt-known-answer -c misata.yaml --declaration orders.amount \\
            --model fct_monthly_revenue --column revenue
        misata dbt-known-answer -c misata.yaml --declaration orders.amount \\
            --model fct_revenue --column revenue --grain quarter --period-column quarter
    """
    from misata.dbt import detect_dbt_project
    from misata.dbt.known_answer import KnownAnswerError, answer_key, write_answer_key
    from misata.yaml_schema import load_schema_file

    project = detect_dbt_project(Path(project_dir) if project_dir else None)
    if project is None:
        fail("No dbt_project.yml at or above this directory; pass --project-dir.", EXIT_USAGE)
    try:
        key = answer_key(load_schema_file(config), declaration, model=model, column=column,
                         grain=grain, period_column=period_column,
                         group_column=group_column, tolerance=tolerance)
    except (KnownAnswerError, ValueError) as exc:
        fail(str(exc), EXIT_USAGE)
    seed_name = name or f"known_{model}_{column}"
    try:
        seed_path, test_path = write_answer_key(key, project, name=seed_name,
                                                schema_file=Path(config).name, force=force)
    except FileExistsError as exc:
        fail(str(exc), EXIT_FAILED)
    console.print(f"  [green]✓[/green] {seed_path} — {len(key.rows)} row(s), "
                  f"{key.declaration.qualified} per {key.grain}")
    console.print(f"  [green]✓[/green] {test_path}")
    console.print("\n[dim]Next:[/dim] [cyan]dbt build[/cyan]")
    emit(seed=str(seed_path), test=str(test_path), rows=len(key.rows),
         declaration=key.declaration.qualified, grain=key.grain)
