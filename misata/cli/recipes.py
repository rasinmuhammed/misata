"""The ``recipe`` command group: reusable, reproducible generation runs.
"""

import time
from pathlib import Path
from typing import Any, Dict, Optional

import click

from misata import SchemaConfig, __version__
from misata.audit import AuditLogger
from misata.cli._common import (
    _generate_tables,
    _load_schema,
    _load_yaml_or_json,
    _serialize_quality_report,
    _serialize_validation_report,
    _write_json,
    console,
    main,
    print_banner,
)
from misata.db import load_tables_from_db, seed_database
from misata.quality import check_quality
from misata.recipes import RecipeSpec, RunManifest, load_recipe, save_recipe, utc_now
from misata.reporting import build_oracle_report
from misata.story_parser import StoryParser
from misata.validation import validate_data


def _resolve_recipe_schema(recipe: RecipeSpec, rows: int) -> SchemaConfig:
    if recipe.schema_config is not None:
        schema_config = recipe.to_schema_config()
        if schema_config is None:
            raise ValueError("Recipe schema_config could not be parsed.")
        return schema_config

    parser = StoryParser()
    return parser.parse(recipe.story, default_rows=rows)


def _schema_payload(path: str) -> Dict[str, Any]:
    """The mapping a recipe embeds for the schema file at ``path``.

    The file is read as ``generate -c`` reads it, so one it refuses exits 2.
    A YAML or JSON schema is embedded as written; a DDL file as the schema
    it describes.
    """
    schema = _load_schema(path)
    if Path(path).suffix.lower() == ".sql":
        return schema.model_dump(mode="json", exclude_none=True)
    return _load_yaml_or_json(path)


@main.group()
def recipe() -> None:
    """Create and run reusable Misata recipes."""
    pass


@recipe.command("init")
@click.option("--name", type=str, default="my_recipe", help="Recipe name")
@click.option("--story", type=str, default=None, help="Natural language description for the dataset")
@click.option(
    "--schema-config",
    type=click.Path(exists=True),
    default=None,
    help="Existing schema configuration file to embed",
)
@click.option("--seed", type=int, default=None, help="Random seed for reproducibility")
@click.option(
    "--output-dir",
    type=click.Path(),
    default="./generated_data",
    help="Output directory for generated data and reports",
)
@click.option("--db-url", type=str, default=None, help="Optional database URL to seed on recipe runs")
@click.option("--validation/--no-validation", default=True, help="Run validation checks after generation")
@click.option("--quality/--no-quality", default=True, help="Run quality checks after generation")
@click.option("--audit/--no-audit", default=False, help="Capture audit trail for recipe runs")
@click.option(
    "--output",
    type=click.Path(),
    default="recipe.yaml",
    help="Recipe file to create",
)
def recipe_init(
    name: str,
    story: Optional[str],
    schema_config: Optional[str],
    seed: Optional[int],
    output_dir: str,
    db_url: Optional[str],
    validation: bool,
    quality: bool,
    audit: bool,
    output: str,
) -> None:
    """Create a starter YAML recipe."""
    print_banner()

    schema_payload = _schema_payload(schema_config) if schema_config else None
    recipe_story = story if story or schema_payload is None else None
    if recipe_story is None and schema_payload is None:
        recipe_story = "Describe your dataset here"

    recipe_spec = RecipeSpec(
        name=name,
        story=recipe_story,
        schema_config=schema_payload,
        seed=seed,
        output_dir=output_dir,
        db_url=db_url,
        validation=validation,
        quality=quality,
        audit=audit,
    )
    recipe_path = save_recipe(recipe_spec, output)

    console.print(f"[green]✓ Recipe saved to: {recipe_path}[/green]")
    console.print(f"   Run it with: [cyan]misata recipe run --config {recipe_path}[/cyan]")


@recipe.command("run")
@click.option(
    "--config",
    "config_path",
    type=click.Path(exists=True),
    required=True,
    help="Path to the YAML recipe file",
)
@click.option(
    "--rows",
    type=int,
    default=10000,
    help="Default rows when the recipe uses story-based parsing",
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
    default=10_000,
    help="Rows per insert when the recipe seeds a database. The rows generated "
         "are the same at any batch size.",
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
def recipe_run(
    config_path: str,
    rows: int,
    db_create: bool,
    db_truncate: bool,
    db_batch_size: int,
    smart: bool,
    smart_no_llm: bool,
) -> None:
    """Run a recipe and write report artifacts."""
    print_banner()

    recipe_spec = load_recipe(config_path)
    output_dir = Path(recipe_spec.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    manifest = RunManifest(
        recipe_name=recipe_spec.name,
        misata_version=__version__,
        status="running",
        started_at=utc_now(),
        seed=recipe_spec.seed,
        output_dir=str(output_dir),
        db_url=recipe_spec.db_url,
    )
    manifest_path = output_dir / "run_manifest.json"

    audit_logger: Optional[AuditLogger] = None
    audit_session_id: Optional[str] = None
    started = time.time()
    audit_closed = False

    try:
        schema_config = _resolve_recipe_schema(recipe_spec, rows)
        if recipe_spec.seed is not None:
            schema_config.seed = recipe_spec.seed

        console.print(f"📦 Recipe: [bold]{recipe_spec.name}[/bold]")
        console.print(f"📁 Output: [cyan]{output_dir}[/cyan]")

        if recipe_spec.audit:
            audit_logger = AuditLogger(db_path=str(output_dir / "audit.db"))
            audit_session_id = audit_logger.start_session()
            audit_logger.log(
                "recipe_loaded",
                {
                    "recipe_name": recipe_spec.name,
                    "config_path": str(Path(config_path).resolve()),
                },
            )

        if recipe_spec.db_url:
            console.print("\n🗄️  Seeding database from recipe...")
            report = seed_database(
                schema_config,
                recipe_spec.db_url,
                create=db_create,
                truncate=db_truncate,
                batch_size=db_batch_size,
                smart_mode=smart,
                use_llm=not smart_no_llm,
            )
            table_rows = report.table_rows
            tables = load_tables_from_db(recipe_spec.db_url, tables=list(table_rows.keys()))
            if audit_logger is not None:
                audit_logger.log_data_generation(table_rows, report.total_rows, int(report.duration_seconds * 1000))
        else:
            sink = _generate_tables(
                schema_config,
                str(output_dir),
                smart=smart,
                smart_no_llm=smart_no_llm,
            )
            table_rows = sink.rows
            tables = {table_name: sink.read(table_name) for table_name in table_rows}
            if audit_logger is not None:
                audit_logger.log_data_generation(table_rows, sum(table_rows.values()), int((time.time() - started) * 1000))

        manifest.tables = table_rows
        manifest.total_rows = sum(table_rows.values())

        if recipe_spec.validation:
            validation_report = validate_data(tables, schema_config)
            validation_path = output_dir / "validation_report.json"
            _write_json(validation_path, _serialize_validation_report(validation_report))
            manifest.artifacts["validation_report"] = str(validation_path)
            if audit_logger is not None:
                audit_logger.log_validation(
                    passed=not validation_report.has_errors,
                    score=100.0 if validation_report.is_clean else 75.0,
                    issues_count=len(validation_report.issues),
                )

        if recipe_spec.quality:
            quality_report = check_quality(tables, relationships=schema_config.relationships, schema=schema_config)
            quality_path = output_dir / "quality_report.json"
            _write_json(quality_path, _serialize_quality_report(quality_report))
            manifest.artifacts["quality_report"] = str(quality_path)

        oracle_payload = build_oracle_report(
            tables,
            schema_config,
            seed=schema_config.seed,
            row_counts=table_rows,
            validation_report=validation_report if recipe_spec.validation else None,
            quality_report=quality_report if recipe_spec.quality else None,
        )
        oracle_path = output_dir / "oracle_report.json"
        _write_json(oracle_path, oracle_payload)
        manifest.artifacts["oracle_report"] = str(oracle_path)

        if audit_logger is not None and audit_session_id is not None:
            audit_logger.end_session(audit_session_id)
            audit_closed = True
            audit_summary = audit_logger.get_session_summary(audit_session_id)
            audit_path = output_dir / "audit_report.json"
            _write_json(audit_path, audit_summary)
            manifest.artifacts["audit_report"] = str(audit_path)
            manifest.artifacts["audit_db"] = str(output_dir / "audit.db")

        manifest.status = "success"
        manifest.completed_at = utc_now()
        manifest.artifacts["run_manifest"] = str(manifest_path)
        _write_json(manifest_path, manifest.model_dump())

        console.print(f"[green]✓ Recipe run completed in {time.time() - started:.2f}s[/green]")
        console.print(f"   Manifest: [cyan]{manifest_path}[/cyan]")
        for artifact_name, artifact_path in manifest.artifacts.items():
            if artifact_name == "run_manifest":
                continue
            console.print(f"   {artifact_name}: [cyan]{artifact_path}[/cyan]")

    except Exception as exc:
        manifest.status = "failed"
        manifest.completed_at = utc_now()
        manifest.error = str(exc)
        manifest.artifacts["run_manifest"] = str(manifest_path)
        _write_json(manifest_path, manifest.model_dump())
        raise
    finally:
        if audit_logger is not None and audit_session_id is not None and not audit_closed:
            audit_logger.end_session(audit_session_id)
