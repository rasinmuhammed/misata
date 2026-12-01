"""The root ``misata`` command group and the helpers its commands share.

Every command module registers on :data:`main` and reads schemas, writes
reports and generates tables through the functions here, so loading,
serialisation and sink handling behave the same in every command.
"""

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Optional

import click
import numpy as np
import yaml
from rich.console import Console
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn

from misata import SchemaConfig, __version__
from misata.cli_interpretation import SentenceCheck
from misata.cli_output import EXIT_USAGE, MisataGroup, emit, fail
from misata.schema import ScenarioEvent
from misata.simulator import DataSimulator

if TYPE_CHECKING:
    from misata.sinks import Sink


console = Console()


def _apply_scenario_file(schema_config: SchemaConfig, scenario_path: str) -> None:
    with open(scenario_path, "r") as f:
        content = f.read()

    try:
        data = yaml.safe_load(content)
    except Exception:
        data = json.loads(content)

    if isinstance(data, dict) and "events" in data:
        events = data["events"]
    else:
        events = data

    if not isinstance(events, list):
        raise ValueError("Scenario file must be a list of events or contain 'events' list.")

    for event in events:
        schema_config.events.append(ScenarioEvent(**event))


def _load_yaml_or_json(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        content = f.read()

    try:
        data = yaml.safe_load(content)
    except Exception:
        data = json.loads(content)

    if not isinstance(data, dict):
        raise ValueError(f"Expected a mapping in {path}")
    return data


def _load_schema(path: str, seed: Optional[int] = None,
                 rows: Optional[int] = None) -> SchemaConfig:
    """A schema from misata.yaml, a SchemaConfig dump, or the dict schema form.

    A file that does not describe a valid schema exits 2 with the reason.
    """
    from misata.errors import SchemaValidationError
    from misata.yaml_schema import load_schema_file

    try:
        return load_schema_file(path, seed=seed, rows=rows)
    except SchemaValidationError as exc:
        # The loader names the file in every problem it reports.
        fail(str(exc), EXIT_USAGE)
    except ValueError as exc:
        fail(f"{path}: {exc}", EXIT_USAGE)


def _load_yaml_config(path: str, rows: int, seed: Optional[int]) -> SchemaConfig:
    """A misata.yaml file; one the format refuses exits 2 with the reason."""
    from misata.errors import SchemaValidationError
    from misata.yaml_schema import load_yaml_schema

    try:
        return load_yaml_schema(path, rows=rows, seed=seed)
    except SchemaValidationError as exc:
        fail(str(exc), EXIT_USAGE)


def _write_json(path: Path, payload: Dict[str, Any]) -> None:
    def _default(value: Any) -> Any:
        if isinstance(value, np.generic):
            return value.item()
        if isinstance(value, Path):
            return str(value)
        raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")

    path.write_text(json.dumps(payload, indent=2, default=_default), encoding="utf-8")


def _serialize_quality_report(report: Any) -> Dict[str, Any]:
    return {
        "score": report.score,
        "passed": report.passed,
        "summary": report.summary(),
        "stats": report.stats,
        "issues": [
            {
                "severity": issue.severity,
                "category": issue.category,
                "table": issue.table,
                "column": issue.column,
                "message": issue.message,
                "details": issue.details,
            }
            for issue in report.issues
        ],
    }


def _serialize_validation_report(report: Any) -> Dict[str, Any]:
    return {
        "is_clean": report.is_clean,
        "has_errors": report.has_errors,
        "has_warnings": report.has_warnings,
        "tables_checked": report.tables_checked,
        "columns_checked": report.columns_checked,
        "total_rows": report.total_rows,
        "summary": report.summary(),
        "issues": [
            {
                "severity": issue.severity.value,
                "table": issue.table,
                "column": issue.column,
                "message": issue.message,
                "affected_rows": issue.affected_rows,
                "sample_values": issue.sample_values,
            }
            for issue in report.issues
        ],
    }


def _open_sink(schema_config: SchemaConfig, output_dir: str, fmt: str,
               partition_by: str | None) -> "Sink":
    from misata.sinks import SinkError, open_sink

    try:
        return open_sink(fmt, output_dir, schema_config, partition_by=partition_by)
    except (SinkError, ImportError) as exc:
        fail(str(exc), EXIT_USAGE)


def _generate_tables(
    schema_config: SchemaConfig,
    output_dir: str,
    *,
    smart: bool,
    smart_no_llm: bool,
    fmt: str = "csv",
    partition_by: Optional[str] = None,
    check: SentenceCheck | None = None,
) -> "Sink":
    """Generate every table into ``output_dir``, batch by batch; return the closed sink.

    Files are written in the simulator's own batches, so how a file is
    formatted never depends on a database batch size. With a strict ``check`` the batches are held and measured first, and the
    output directory is only created once the sentence's claims have held.
    """
    from misata.sinks import SinkError

    held = check if check is not None and check.strict else None
    early = None if held else _open_sink(schema_config, output_dir, fmt, partition_by)
    console.print("\n⚙️  Initializing simulator...")
    simulator = DataSimulator(
        schema_config,
        smart_mode=smart,
        use_llm=not smart_no_llm,
    )

    console.print(f"\n🔧 Generating {len(schema_config.tables)} table(s)...\n")

    batches = simulator.generate_all(bounded_memory=True)
    if held is not None:
        batches = held.vet_held(batches)
    sink = early if early is not None else _open_sink(schema_config, output_dir, fmt, partition_by)

    with sink, Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        TextColumn("{task.completed:,} rows"),
        console=console,
    ) as progress:
        task = progress.add_task("Generating data...", total=None)

        for table_name, batch_df in batches:
            try:
                sink.write(table_name, batch_df)
            except SinkError as exc:
                fail(str(exc), EXIT_USAGE)
            progress.update(task, advance=len(batch_df), description=f"Generating {table_name}...")

    if check is not None and held is None:
        check.vet_written(sink)

    console.print("\n" + "=" * 70)
    console.print(simulator.get_summary())
    console.print("=" * 70)
    emit(output_dir=str(Path(output_dir).resolve()), format=fmt,
         tables={name: {"rows": rows, "files": [str(f.resolve()) for f in sink.files(name)]}
                 for name, rows in sink.rows.items()})
    return sink


def print_banner():
    """Print the Misata banner."""
    console.print(Panel.fit(
        "[bold purple]Misata[/bold purple] [dim]- declare the outcome, get data that matches it[/dim]",
        border_style="purple"
    ))


@click.group(cls=MisataGroup)
@click.version_option(version=__version__)
@click.option("--plugin", "plugins", multiple=True, envvar="MISATA_PLUGINS",
              help="Python module that registers custom generators "
                   "(@misata.generator). Repeatable; also read from "
                   "MISATA_PLUGINS (space-separated). Example: "
                   "misata --plugin my_generators generate --config misata.yaml")
def main(plugins: tuple = ()) -> None:
    """
    Misata - declare the outcome, get data that matches it

    Generate industry-realistic data from natural language stories.
    """
    if plugins:
        from misata.plugins import load_plugins
        names = [n for p in plugins for n in str(p).split()]
        try:
            load_plugins(names)
        except ImportError as e:
            raise click.UsageError(f"--plugin: could not import {e.name or e}") from e


def _attestation_data(attestation: Any) -> Dict[str, Any]:
    """The parts of an attestation an agent acts on."""
    invariants = attestation.invariants
    return {
        "result": attestation.statement["predicate"]["result"],
        "invariants_held": len(invariants) - len(attestation.failures),
        "invariants_total": len(invariants),
        "failures": attestation.failures,
        "files": {name: str(path) for name, path in attestation.files.items()},
    }
