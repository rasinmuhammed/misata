"""Commands that turn a sentence, a schema or a template into data.

``init``, ``generate``, ``parse``, ``graph``, ``mimic``, ``examples``,
``template`` and ``templates-list``.
"""

import os
import sys
import time
from pathlib import Path
from typing import Any, NamedTuple, Optional, Tuple

import click
from rich.markup import escape
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table as RichTable

from misata import SchemaConfig
from misata._shared import attach_capsule
from misata.cli._common import (
    _apply_scenario_file,
    _attestation_data,
    _generate_tables,
    _load_schema,
    _write_json,
    console,
    main,
    print_banner,
)
from misata.cli_interpretation import SentenceCheck, parsed_interpretation
from misata.cli_output import EXIT_FAILED, EXIT_USAGE, emit, fail, json_mode
from misata.codegen import ScriptGenerator
from misata.db import load_tables_from_db, seed_database
from misata.reporting import build_oracle_report
from misata.simulator import DataSimulator
from misata.story_parser import StoryParser
from misata.yaml_schema import MISATA_YAML_TEMPLATE, save_yaml_schema


@main.command("init")
@click.option("--db", type=str, default=None,
              help="Database URL to introspect (e.g., postgresql://localhost/myapp)")
@click.option("--story", "-s", type=str, default=None,
              help='Natural language description (e.g., "A SaaS company with users")')
@click.option("--output", "-o", type=click.Path(), default="misata.yaml",
              help="Output file path (default: misata.yaml)")
@click.option("--rows", "-n", type=int, default=1000,
              help="Default row count per table (default: 1000)")
@click.option("--seed", type=int, default=42, help="Random seed (default: 42)")
@click.option("--force", is_flag=True, default=False,
              help="Overwrite existing file without prompting")
def init(db: Optional[str], story: Optional[str], output: str,
         rows: int, seed: int, force: bool) -> None:
    """Scaffold a misata.yaml schema file in the current directory.

    \b
    Examples:
        misata init                                    # commented template
        misata init --story "A SaaS company"          # from natural language
        misata init --db postgresql://localhost/myapp  # from existing database
        git commit misata.yaml
        misata generate                                # teammates regenerate data
    """
    out_path = Path(output)
    if out_path.exists() and not force:
        fail(f"{output} already exists. Use --force to overwrite.", EXIT_USAGE)

    if db:
        try:
            from misata.introspect import schema_from_db
            console.print(f"Introspecting schema from [cyan]{db}[/cyan] ...")
            schema = schema_from_db(db, default_rows=rows)
            schema.seed = seed
            save_yaml_schema(schema, out_path)
            console.print(f"[green]Detected {len(schema.tables)} table(s) → {output}[/green]")
        except Exception as exc:  # noqa: BLE001 - any driver error ends the command
            fail(f"DB introspection failed: {exc}", EXIT_FAILED)
    elif story:
        try:
            schema = StoryParser().parse(story, default_rows=rows)
            schema.seed = seed
            save_yaml_schema(schema, out_path)
            console.print(f"[green]Parsed {len(schema.tables)} table(s) → {output}[/green]")
        except Exception as exc:  # noqa: BLE001 - any parser error ends the command
            fail(f"Story parsing failed: {exc}", EXIT_USAGE)
    else:
        out_path.write_text(MISATA_YAML_TEMPLATE, encoding="utf-8")
        console.print(f"[green]Template written → {output}[/green]")

    console.print(f"\n  Edit [cyan]{output}[/cyan], then run:")
    console.print("    [bold cyan]misata generate[/bold cyan]")


@main.command()
@click.option(
    "--story",
    "-s",
    type=str,
    help="Natural language description of the data to generate",
)
@click.option(
    "--config",
    "-c",
    type=click.Path(exists=True),
    help="Path to YAML configuration file",
)
@click.option(
    "--sqlalchemy",
    type=str,
    default=None,
    help="SQLAlchemy target for schema (module:Base or module:metadata)",
)
@click.option(
    "--output-dir",
    "-o",
    type=click.Path(),
    default="./generated_data",
    help="Output directory for CSV files (default: ./generated_data)",
)
@click.option(
    "--rows",
    "-n",
    type=int,
    default=10000,
    help="Default number of rows (if not specified in story/config)",
)
@click.option(
    "--seed",
    type=int,
    default=None,
    help="Random seed for reproducibility",
)
@click.option(
    "--use-llm",
    is_flag=True,
    default=False,
    help="Use LLM for intelligent schema generation",
)
@click.option(
    "--provider",
    "-p",
    type=click.Choice(["groq", "openai", "ollama"]),
    default=None,
    help="LLM provider (groq, openai, ollama). Default: MISATA_PROVIDER env or groq",
)
@click.option(
    "--model",
    "-m",
    type=str,
    default=None,
    help="LLM model name (e.g., llama3, gpt-4o-mini)",
)
@click.option(
    "--export-script",
    type=click.Path(),
    default=None,
    help="Export a standalone Python script instead of generating data",
)
@click.option(
    "--scenario",
    type=click.Path(exists=True),
    default=None,
    help="Path to scenario YAML/JSON file to apply",
)
@click.option(
    "--db-url",
    type=str,
    default=None,
    help="Database URL to seed directly (e.g., sqlite:///tmp.db, postgresql://...)",
)
@click.option(
    "--db-create/--no-db-create",
    default=False,
    help="Create tables in the database if missing",
)
@click.option(
    "--db-truncate/--no-db-truncate",
    default=False,
    help="Truncate tables before inserting new data",
)
@click.option(
    "--db-batch-size",
    type=int,
    default=None,
    help="Batch size for DB seeding (defaults to generator batch size)",
)
@click.option(
    "--smart/--no-smart",
    default=False,
    help="Enable smart, domain-aware value generation",
)
@click.option(
    "--smart-no-llm",
    is_flag=True,
    default=False,
    help="Disable LLM for smart value generation (use curated pools only)",
)
@click.option(
    "--locale",
    type=str,
    default=None,
    help=(
        "Locale for names, addresses, phone formats, and salary distributions "
        "(e.g. de_DE, pt_BR, ja_JP, hi_IN). Auto-detected from story when not set."
    ),
)
@click.option(
    "--oracle/--no-oracle",
    default=True,
    help="Write a proof-oriented oracle_report.json with validation, quality, locale, privacy, and fidelity checks.",
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["csv", "jsonl", "parquet", "duckdb"]),
    default="csv",
    show_default=True,
    help="csv, jsonl and parquet write one file per table; duckdb writes every table "
         "into OUTPUT_DIR/data.duckdb. Rows are written as they are generated.",
)
@click.option(
    "--partition-by",
    "partition_by",
    type=str,
    default=None,
    help="With --format parquet, write each table that has this column Hive-style: "
         "TABLE/COLUMN=VALUE/part-00000.parquet.",
)
@click.option(
    "--attest",
    "attest_output",
    is_flag=True,
    default=False,
    help="Attest the written files against the schema: writes attestation.intoto.json, "
         "attestation.dsse.json and verify.py, and exits 1 if a declaration does not hold.",
)
@click.option(
    "--strict",
    is_flag=True,
    default=False,
    help="With --story, refuse (exit 3, nothing written) when any part of the sentence is not "
         "honoured, judged from the parse and again from the generated rows, which are held "
         "in memory until measured, before any file or database row is written.",
)
@click.option(
    "--capsule",
    type=click.Path(exists=True),
    default=None,
    help="Capsule JSON whose vocabularies override built-in pools (see `misata capsule`).",
)
@click.option(
    "--preset",
    type=click.Choice(["demo", "test", "load", "ml", "eval"]),
    default=None,
    help="Use-case defaults: demo (dates up to the reference day, clean), test (small, "
         "fixed seed), load (x10 rows), ml (declared dirt), eval (demo dates, modest dirt).",
)
def generate(
    story: Optional[str],
    config: Optional[str],
    sqlalchemy: Optional[str],
    output_dir: str,
    rows: int,
    seed: Optional[int],
    use_llm: bool,
    provider: Optional[str],
    model: Optional[str],
    export_script: Optional[str],
    scenario: Optional[str],
    db_url: Optional[str],
    db_create: bool,
    db_truncate: bool,
    db_batch_size: Optional[int],
    smart: bool,
    smart_no_llm: bool,
    locale: Optional[str],
    oracle: bool,
    capsule: Optional[str],
    preset: Optional[str] = None,
    output_format: str = "csv",
    partition_by: Optional[str] = None,
    attest_output: bool = False,
    strict: bool = False,
) -> None:
    """
    Generate synthetic data from a story or configuration file.

    Examples:

        # From natural language story (rule-based)
        misata generate --story "A SaaS company with 50K users, 20% churn in Q3"

        # From story with LLM (requires GROQ_API_KEY)
        misata generate --story "SaaS company with churn" --use-llm

        # From configuration file
        misata generate --config config.yaml --output-dir ./data
    """
    print_banner()
    story_report = None

    # Auto-detect misata.yaml when no source is given
    if not story and not config and not sqlalchemy and not db_url:
        if Path("misata.yaml").exists():
            config = "misata.yaml"
            console.print("[dim]Auto-detected misata.yaml in current directory.[/dim]")
        else:
            fail("Provide --story, --config, --sqlalchemy or --db-url, or run "
                 "`misata init` to scaffold a misata.yaml file.", EXIT_USAGE)

    _require_sentence_for_strict(strict, story, config, sqlalchemy, use_llm)

    if sum(1 for x in [story, config, sqlalchemy] if x) > 1:
        console.print("[yellow]Warning: Multiple schema sources provided. Using priority: config > sqlalchemy > story.[/yellow]")

    if config:
        console.print(f"Loading schema from: [cyan]{config}[/cyan]")
        schema_config = _load_schema(config, seed=seed, rows=rows)
    elif sqlalchemy:
        from misata.introspect import load_sqlalchemy_target, schema_from_sqlalchemy

        console.print(f"🔍 Loading SQLAlchemy schema from: [cyan]{sqlalchemy}[/cyan]")
        target = load_sqlalchemy_target(sqlalchemy)
        schema_config = schema_from_sqlalchemy(target, default_rows=rows)
    elif db_url and not story:
        # Auto-introspect schema from database
        from misata.introspect import schema_from_db

        console.print(f"🔍 Introspecting schema from: [cyan]{db_url}[/cyan]")
        schema_config = schema_from_db(db_url, default_rows=rows)
        console.print(f"✅ Found {len(schema_config.tables)} table(s)")
    else:
        console.print(f"📖 Parsing story: [italic]{story}[/italic]\n")

        if use_llm:
            try:
                from misata.llm_parser import LLMSchemaGenerator

                # Determine provider for display
                display_provider = provider or os.environ.get("MISATA_PROVIDER", "groq")
                display_model = model or LLMSchemaGenerator.PROVIDERS.get(display_provider, {}).get("default_model", "")

                console.print(f"🧠 [purple]Using {display_provider.title()} ({display_model}) for intelligent parsing...[/purple]")

                with console.status("[purple]Generating schema with AI...[/purple]"):
                    llm = LLMSchemaGenerator(provider=provider, model=model)
                    schema_config = llm.generate_from_story(story, default_rows=rows)

                console.print("✅ [green]LLM schema generated successfully![/green]")
            except ImportError as e:
                fail(f"{e}. Install LLM support with: pip install \"misata[llm]\"", EXIT_FAILED)
            except ValueError as e:
                if "API key required" in str(e):
                    fail(f"{e}. Set GROQ_API_KEY or OPENAI_API_KEY, or use --provider ollama "
                         "(local, no key needed).", EXIT_FAILED)
                raise
        else:
            # Rule-based parsing (original)
            parser = StoryParser()
            schema_config = parser.parse(story, default_rows=rows)
            story_report = parsed_interpretation(parser, strict)

            if parser.detected_domain:
                console.print(f"✓ Detected domain: [green]{parser.detected_domain}[/green]")
            if parser.scale_params:
                console.print(f"✓ Detected scale: [green]{parser.scale_params}[/green]")
            if parser.temporal_events:
                console.print(f"✓ Detected events: [green]{len(parser.temporal_events)}[/green]")

    # LLM Schema Enrichment: enrich existing schemas with AI intelligence
    if use_llm and (config or sqlalchemy or (db_url and not story)):
        try:
            from misata.llm_parser import LLMSchemaGenerator

            display_provider = provider or os.environ.get("MISATA_PROVIDER", "groq")
            display_model = model or LLMSchemaGenerator.PROVIDERS.get(display_provider, {}).get("default_model", "")

            console.print(f"\n🧠 [purple]Enriching schema with {display_provider.title()} ({display_model})...[/purple]")
            console.print("   Inferring domain, distributions, correlations, and business rules...")

            with console.status("[purple]AI is analyzing your schema...[/purple]"):
                llm = LLMSchemaGenerator(provider=provider, model=model)
                schema_config = llm.enrich_schema(schema_config)

            # Count enrichments
            ref_count = sum(1 for t in schema_config.tables if t.is_reference and t.inline_data)
            constraint_count = sum(len(t.constraints) for t in schema_config.tables)
            console.print("✅ [green]Schema enriched![/green]")
            if ref_count:
                console.print(f"   📚 Reference tables with real data: {ref_count}")
            if constraint_count:
                console.print(f"   📏 Business rules inferred: {constraint_count}")
        except ImportError as e:
            fail(f"{e}. Install LLM support with: pip install \"misata[llm]\"", EXIT_FAILED)
        except ValueError as e:
            if "API key required" in str(e):
                fail(f"{e}. Set GROQ_API_KEY or OPENAI_API_KEY, or use --provider ollama "
                     "(local, no key needed).", EXIT_FAILED)
            raise

    # Apply scenario file if provided
    if scenario:
        _apply_scenario_file(schema_config, scenario)

    # Set seed if provided
    if seed is not None:
        schema_config.seed = seed

    if preset:
        object.__setattr__(schema_config, "preset", preset)
        console.print(f"Preset: [cyan]{preset}[/cyan]")

    # Attach capsule file: its vocabularies beat built-in pools
    if capsule:
        attach_capsule(schema_config, capsule)
        console.print(f"💊 Using capsule: [cyan]{capsule}[/cyan]")

    # Inject locale: --locale flag overrides auto-detected locale from story parser
    _effective_locale = locale
    if not _effective_locale:
        _effective_locale = getattr(
            getattr(schema_config, "realism", None), "locale", None
        )
    if _effective_locale:
        from misata.schema import RealismConfig
        if schema_config.realism is None:
            object.__setattr__(schema_config, "realism", RealismConfig())
        object.__setattr__(schema_config.realism, "locale", _effective_locale)
        console.print(f"   Locale: [cyan]{_effective_locale}[/cyan]")

    # Display schema info
    console.print(f"\n📋 Schema: [bold]{schema_config.name}[/bold]")
    console.print(f"   Tables: {len(schema_config.tables)}")
    console.print(f"   Relationships: {len(schema_config.relationships)}")
    console.print(f"   Events: {len(schema_config.events)}")

    # Export script or generate data
    if export_script:
        _show_interpretation(story_report)
        console.print("\n📝 Generating standalone script...")
        generator = ScriptGenerator(schema_config)
        generator.generate(
            export_script,
            include_export=db_url is None,
            db_url=db_url,
            db_create=db_create,
            db_truncate=db_truncate,
            smart_mode=smart,
            use_llm=not smart_no_llm,
        )
        console.print(f"[green]✓ Script saved to: {export_script}[/green]")
        return

    if db_url:
        _seed_generated(schema_config, db_url, story_report, strict=strict, create=db_create,
                        truncate=db_truncate, batch_size=db_batch_size, smart=smart,
                        smart_no_llm=smart_no_llm, oracle_dir=output_dir if oracle else None)
        return

    # Generate data
    batch_size = db_batch_size if db_batch_size is not None else 10_000
    start_time = time.time()
    check = SentenceCheck(story_report, schema_config, strict) if story_report is not None else None
    sink = _generate_tables(
        schema_config,
        output_dir,
        smart=smart,
        smart_no_llm=smart_no_llm,
        batch_size=batch_size,
        fmt=output_format,
        partition_by=partition_by,
        check=check,
    )
    table_rows = sink.rows
    if check is not None:
        _show_interpretation(check.report)

    elapsed = time.time() - start_time

    # Display summary
    console.print(f"\n⏱️  Generation time: [cyan]{elapsed:.2f} seconds[/cyan]")

    # Calculate performance metrics
    total_rows = sum(table_rows.values())
    rows_per_sec = total_rows / elapsed if elapsed > 0 else 0
    console.print(f"🚀 Performance: [green]{rows_per_sec:,.0f} rows/second[/green]")

    console.print(f"\n💾 Data saved to: [cyan]{output_dir}[/cyan]")

    if oracle:
        output_path = Path(output_dir)
        tables = {table_name: sink.read(table_name) for table_name in table_rows}
        oracle_payload = build_oracle_report(
            tables,
            schema_config,
            seed=schema_config.seed,
            row_counts=table_rows,
        )
        oracle_path = output_path / "oracle_report.json"
        _write_json(oracle_path, oracle_payload)
        console.print(f"🔮 Oracle report: [cyan]{oracle_path}[/cyan]")
        emit(oracle_report=str(oracle_path.resolve()))

    if attest_output:
        from misata.attestation import AttestationError, attest

        try:
            attestation = attest(output_dir, schema_config, spec_path=config)
        except AttestationError as exc:
            fail(f"Attestation: {exc}", EXIT_USAGE)
        style = "green" if attestation.passed else "red"
        console.print(f"[{style}]{attestation.summary()}[/{style}]")
        emit(attestation=_attestation_data(attestation))
        if not attestation.passed:
            sys.exit(1)

    console.print("\n[bold green]✓ Done![/bold green]")
    _studio_hint(console)


def _seed_generated(schema_config: SchemaConfig, db_url: str, story_report: Any, *, strict: bool,
                    create: bool, truncate: bool, batch_size: int | None, smart: bool,
                    smart_no_llm: bool, oracle_dir: str | None) -> None:
    """Seed ``db_url`` with the generated rows, optionally writing an oracle report.

    In strict mode the rows are held and measured against the sentence before
    any is inserted; a claim they contradict refuses the run and the seed's
    transaction rolls back, so nothing is written.
    """
    check = SentenceCheck(story_report, schema_config, strict) if story_report is not None and strict else None
    if check is None:
        _show_interpretation(story_report)
    console.print("\n🗄️  Seeding database...")
    report = seed_database(
        schema_config,
        db_url,
        create=create,
        truncate=truncate,
        batch_size=batch_size if batch_size is not None else 10_000,
        smart_mode=smart,
        use_llm=not smart_no_llm,
        review=check.vet_held if check is not None else None,
    )
    if check is not None:
        _show_interpretation(check.report)
    console.print(f"[green]✓ Seeded {report.total_rows:,} rows into {report.dialect}[/green]")
    console.print(f"⏱️  Time: [cyan]{report.duration_seconds:.2f} seconds[/cyan]")
    if oracle_dir is not None:
        output_path = Path(oracle_dir)
        output_path.mkdir(parents=True, exist_ok=True)
        tables = load_tables_from_db(db_url, tables=list(report.table_rows.keys()))
        oracle_payload = build_oracle_report(
            tables,
            schema_config,
            seed=schema_config.seed,
            row_counts=report.table_rows,
        )
        oracle_path = output_path / "oracle_report.json"
        _write_json(oracle_path, oracle_payload)
        console.print(f"🔮 Oracle report: [cyan]{oracle_path}[/cyan]")


def _require_sentence_for_strict(strict: bool, story: Optional[str], config: Optional[str],
                                 sqlalchemy: Optional[str], use_llm: bool) -> None:
    """Refuse ``--strict`` when no sentence read by the rule parser will be generated from."""
    if strict and (not story or config or sqlalchemy or use_llm):
        fail("--strict checks a --story sentence read by the rule parser; it does not apply "
             "to --config, --sqlalchemy, --db-url without --story, or --use-llm.", EXIT_USAGE)


def _show_interpretation(report: Any) -> None:
    """Print how the sentence was read, and carry the same report in the JSON envelope."""
    if report is None:
        return
    console.print("\n" + report.summary(), markup=False, highlight=False)
    emit(interpretation=report.to_dict())


def _studio_hint(console) -> None:
    """Mention Studio once, ever, after a run that worked.

    The library and Studio lived in separate universes: thousands of installs a
    month that had no idea a browser version existed, and a browser version with
    no way to be found by the people most likely to need it for a colleague.

    The rules that keep this from being an advert in someone's terminal:
    once per machine, only after a successful generate, suppressible with
    `MISATA_NO_HINTS=1`, and phrased as a thing you might need rather than a
    thing we would like to sell. Never fails: a hint that breaks a run is
    infinitely worse than a hint nobody sees.
    """
    if os.environ.get("MISATA_NO_HINTS") or json_mode():
        return
    try:
        marker = Path.home() / ".misata" / ".studio-hint"
        if marker.exists():
            return
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
    except Exception:  # noqa: BLE001
        return  # cannot remember having shown it, so do not show it
    console.print(
        "\n[dim]Need this without writing Python, or a set to hand a "
        "colleague? [/dim][cyan]https://misata.studio[/cyan]"
        "\n[dim]Shown once. Silence it with MISATA_NO_HINTS=1.[/dim]"
    )


@main.command()
@click.argument("description")
@click.option(
    "--output-dir",
    "-o",
    type=click.Path(),
    default="./generated_data",
    help="Output directory for CSV files",
)
def graph(description: str, output_dir: str) -> None:
    """
    REVERSE ENGINEERING: Generate data from a chart description.

    Describe your desired chart pattern and get matching data.

    Example:

        misata graph "Monthly revenue from $100K to $1M over 2 years, with Q2 dips"
    """
    print_banner()

    try:
        from misata.llm_parser import LLMSchemaGenerator

        console.print(f"📊 Graph description: [italic]{description}[/italic]")
        console.print("\n🧠 [purple]Using LLM to reverse-engineer schema...[/purple]")

        with console.status("[purple]Generating schema from chart description...[/purple]"):
            llm = LLMSchemaGenerator()
            schema_config = llm.generate_from_graph(description)

        console.print("✅ [green]Schema generated![/green]")
        console.print(f"\n📋 Schema: [bold]{schema_config.name}[/bold]")

        # Generate data
        simulator = DataSimulator(schema_config)
        console.print("\n🔧 Generating data...")

        start_time = time.time()

        import os
        os.makedirs(output_dir, exist_ok=True)
        files_created = set()
        total_rows = 0

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console,
        ) as progress:
            task = progress.add_task("Generating...", total=None)
            for table_name, batch_df in simulator.generate_all():
                output_path = os.path.join(output_dir, f"{table_name}.csv")
                mode = 'a' if table_name in files_created else 'w'
                header = table_name not in files_created
                batch_df.to_csv(output_path, mode=mode, header=header, index=False)
                files_created.add(table_name)

                total_rows += len(batch_df)
                progress.update(task, advance=len(batch_df))

        elapsed = time.time() - start_time

        console.print(simulator.get_summary())
        console.print(f"\n⏱️  Generation time: [cyan]{elapsed:.2f}s[/cyan]")
        console.print(f"\n[bold green]✓ Data exported to {output_dir}[/bold green]")

    except ValueError as e:
        if "GROQ_API_KEY" in str(e):
            fail("Graph mode needs a Groq API key: export GROQ_API_KEY=... "
                 "(free at https://console.groq.com).", EXIT_FAILED)
        raise


@main.command()
@click.argument("story")
@click.option(
    "--rows",
    "-n",
    type=int,
    default=10000,
    help="Default number of rows",
)
@click.option(
    "--output",
    "-o",
    type=click.Path(),
    default="config.yaml",
    help="Output YAML configuration file",
)
@click.option(
    "--use-llm",
    is_flag=True,
    default=False,
    help="Use LLM for intelligent parsing",
)
def parse(story: str, rows: int, output: str, use_llm: bool) -> None:
    """
    Parse a story and output the generated configuration.

    Useful for reviewing and editing the configuration before generation.

    Example:

        misata parse "SaaS company with 50K users" --output saas_config.yaml
    """
    print_banner()
    console.print(f"Story: [italic]{story}[/italic]\n")

    if use_llm:
        try:
            from misata.llm_parser import LLMSchemaGenerator

            console.print("🧠 [purple]Using LLM for parsing...[/purple]")
            with console.status("[purple]Generating with AI...[/purple]"):
                llm = LLMSchemaGenerator()
                schema_config = llm.generate_from_story(story, default_rows=rows)
        except ImportError as e:
            console.print(f"\n[red]❌ {e}[/red]")
            console.print("   Falling back to rule-based parsing.")
            console.print("   Install LLM support with: [cyan]pip install \"misata[llm]\"[/cyan]")
            parser = StoryParser()
            schema_config = parser.parse(story, default_rows=rows)
        except ValueError as e:
            if "GROQ_API_KEY" in str(e):
                console.print("\n[red]❌ Groq API key required.[/red]")
                console.print("   Falling back to rule-based parsing...")
                parser = StoryParser()
                schema_config = parser.parse(story, default_rows=rows)
            else:
                raise
    else:
        parser = StoryParser()
        schema_config = parser.parse(story, default_rows=rows)

    # Display summary
    console.print("[bold]Generated Configuration:[/bold]")
    console.print(f"  Name: {schema_config.name}")
    console.print(f"  Tables: {len(schema_config.tables)}")
    console.print(f"  Relationships: {len(schema_config.relationships)}")
    console.print(f"  Events: {len(schema_config.events)}")

    # Export to YAML
    generator = ScriptGenerator(schema_config)
    generator.generate_yaml_config(output)

    console.print(f"\n[green]✓ Configuration saved to: {output}[/green]")
    console.print("  Review and edit as needed, then run:")
    console.print(f"    [cyan]misata generate --config {output}[/cyan]")


@main.command()
@click.argument("source", type=click.Path(exists=True))
@click.option("--rows", "-n", type=int, default=None,
              help="Rows to generate (default: same as source file)")
@click.option("--output", "-o", type=click.Path(), default="./synthetic",
              help="Output directory for CSV files (default: ./synthetic)")
@click.option("--seed", type=int, default=None, help="Random seed")
def mimic(source: str, rows: Optional[int], output: str, seed: Optional[int]) -> None:
    """
    Generate a synthetic twin of a CSV file (not a privacy guarantee).

    Misata profiles every column's distribution, cardinality, and semantic
    type, then samples a new dataset with the same structure. The output is
    fitted to real rows and can reproduce rare real values, so it is not
    anonymous; generate from a schema when no real data may go in.

    \b
    Examples:

        misata mimic customers.csv
        misata mimic orders.csv --rows 100000 --output ./synthetic
        misata mimic data.csv --seed 42
    """
    print_banner()
    from misata.profiler import mimic as _mimic

    console.print(f"\n[bold]Profiling:[/bold] [cyan]{source}[/cyan]")
    import pandas as pd
    df = pd.read_csv(source)
    console.print(f"   Source: {len(df):,} rows × {len(df.columns)} columns")

    with console.status("Fitting distributions and generating synthetic twin..."):
        from pathlib import Path as _Path
        table_name = _Path(source).stem
        tables = _mimic(df, rows=rows, seed=seed, table_name=table_name)

    out_dir = Path(output)
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, tdf in tables.items():
        out_path = out_dir / f"{name}.csv"
        tdf.to_csv(out_path, index=False)
        console.print(f"   [green]✓[/green] {name}: {len(tdf):,} rows → {out_path}")

    from misata.publish import write_fitted_marker

    write_fitted_marker(out_dir, source, {name: len(tdf) for name, tdf in tables.items()})
    console.print(f"\n[green]Done.[/green] Synthetic data written to [cyan]{output}[/cyan]")


class Example(NamedTuple):
    """A command ``misata examples`` prints.

    ``caveat`` says what running it takes beyond Misata itself, such as an
    LLM API key, or how it behaves unlike the others; ``None`` when it runs
    as printed and exits.
    """

    scenario: str
    command: str
    caveat: Optional[str] = None


_LLM_KEY = "needs GROQ_API_KEY"

EXAMPLE_COMMANDS: Tuple[Example, ...] = (
    Example("SaaS with churn (rule-based)",
            'misata generate -s "SaaS with 50K users, 20% churn in Q3"'),
    Example("SaaS with LLM",
            'misata generate -s "SaaS with churn patterns" --use-llm', _LLM_KEY),
    Example("E-commerce (LLM)",
            'misata generate -s "E-commerce with 100K orders" --use-llm', _LLM_KEY),
    Example("Pharma services",
            'misata generate -s "Pharma with 500 projects, 50K timesheets"'),
    Example("Graph reverse engineering",
            'misata graph "Revenue from $100K to $1M over 2 years"', _LLM_KEY),
    Example("Quick template", "misata template saas --scale 0.1"),
    Example("Start web UI", "misata serve --port 8000", "runs until stopped"),
)


@main.command()
def examples() -> None:
    """
    Show example stories and usage patterns.
    """
    print_banner()

    for example in EXAMPLE_COMMANDS:
        note = f" [dim]({example.caveat})[/dim]" if example.caveat else ""
        console.print(f"[cyan]{example.scenario}[/cyan]{note}")
        console.print(f"  [green]{escape(example.command)}[/green]", soft_wrap=True)

    console.print("\n[bold]Story Syntax Tips:[/bold]")
    console.print("  • Mention numbers: '50K users', '1M transactions'")
    console.print("  • Specify domain: 'SaaS', 'e-commerce', 'pharma'")
    console.print("  • Add events: 'growth', 'churn', 'crash in Q3'")
    console.print("  • Be specific: '20% churn in Q3 2023'")

    console.print("\n[bold]LLM Mode (--use-llm):[/bold]")
    console.print("  Requires GROQ_API_KEY environment variable")
    console.print("  Get free key: [cyan]https://console.groq.com[/cyan]")

    console.print("\n[bold]Industry Templates:[/bold]")
    console.print("  Available: saas, ecommerce, fitness, healthcare")
    console.print("  Example: [cyan]misata template <name> [OPTIONS][/cyan]")


@main.command()
@click.argument("template_name")
@click.option(
    "--output-dir",
    "-o",
    type=click.Path(),
    default="./generated_data",
    help="Output directory for CSV files",
)
@click.option(
    "--scale",
    "-s",
    type=float,
    default=1.0,
    help="Row count multiplier (e.g., 0.1 for 10%, 2.0 for 2x)",
)
@click.option(
    "--validate/--no-validate",
    default=True,
    help="Run post-generation validation",
)
def template(template_name: str, output_dir: str, scale: float, validate: bool) -> None:
    """
    Generate data from an industry template.

    Available templates: saas, ecommerce, fitness, healthcare

    Examples:

        misata template saas
        misata template ecommerce --scale 0.5
        misata template fitness --output-dir ./fitness_data
    """
    print_banner()

    try:
        from misata.templates import list_templates, template_to_schema

        available = list_templates()
        if template_name not in available:
            console.print(f"[red]Error: Unknown template '{template_name}'[/red]")
            console.print(f"Available templates: [cyan]{', '.join(available)}[/cyan]")
            return

        console.print(f"📋 Loading template: [bold purple]{template_name}[/bold purple]")
        if scale != 1.0:
            console.print(f"   Scale: {scale}x")

        schema_config = template_to_schema(template_name, row_multiplier=scale)

        console.print(f"\n📊 Schema: [bold]{schema_config.name}[/bold]")
        console.print(f"   Tables: {len(schema_config.tables)}")
        console.print(f"   Relationships: {len(schema_config.relationships)}")

        # Count reference vs transactional tables
        ref_tables = sum(1 for t in schema_config.tables if t.is_reference)
        trans_tables = len(schema_config.tables) - ref_tables
        console.print(f"   Reference tables: {ref_tables}")
        console.print(f"   Transactional tables: {trans_tables}")

        # Generate data
        console.print("\n⚙️  Generating data...")
        simulator = DataSimulator(schema_config)

        start_time = time.time()

        import os
        os.makedirs(output_dir, exist_ok=True)
        files_created = set()
        total_rows = 0

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            TextColumn("{task.completed:,} rows"),
            console=console,
        ) as progress:
            task = progress.add_task("Generating...", total=None)

            for table_name, batch_df in simulator.generate_all():
                output_path = os.path.join(output_dir, f"{table_name}.csv")
                mode = 'a' if table_name in files_created else 'w'
                header = table_name not in files_created

                batch_df.to_csv(output_path, mode=mode, header=header, index=False)
                files_created.add(table_name)

                total_rows += len(batch_df)
                progress.update(task, advance=len(batch_df), description=f"Generating {table_name}...")

        elapsed = time.time() - start_time

        console.print(simulator.get_summary())
        console.print(f"\n⏱️  Generation time: [cyan]{elapsed:.2f}s[/cyan]")
        console.print(f"\n[bold green]✓ Data exported to {output_dir}[/bold green]")

        # Run validation if enabled
        if validate:
            console.print("\n🔍 Running validation on exported files...")
            try:
                # Validate by reading back files (or sample)
                # For now, let's read the full files, assuming they fit in memory for small template demos
                # In production, validation should support streaming or sampling
                from pathlib import Path

                import pandas as pd

                from misata.validation import validate_data

                tables = {}
                data_path = Path(output_dir)
                for csv_file in data_path.glob("*.csv"):
                    # Only the schema's own tables are validated; each is read whole.
                    if csv_file.stem in [t.name for t in schema_config.tables]:
                         tables[csv_file.stem] = pd.read_csv(csv_file)

                report = validate_data(tables, schema_config)

                if report.is_clean:
                    console.print("[green]✅ All validations passed![/green]")
                else:
                    console.print(report.summary())
            except Exception as e:
                console.print(f"[yellow]⚠️ Validation failed (memory issue or other): {e}[/yellow]")

    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")
        raise


@main.command()
def templates_list() -> None:
    """
    List available industry templates.
    """
    print_banner()

    from misata.templates import TEMPLATES

    console.print("[bold]Available Industry Templates:[/bold]\n")

    template_table = RichTable(show_header=True, header_style="bold purple")
    template_table.add_column("Template", style="cyan")
    template_table.add_column("Description")
    template_table.add_column("Tables", justify="right")

    for name, template in TEMPLATES.items():
        table_count = len(template["tables"])
        template_table.add_row(name, template["description"], str(table_count))

    console.print(template_table)
    console.print("\nUsage: [cyan]misata template <name> [OPTIONS][/cyan]")
