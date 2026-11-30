"""Commands that package, solve and publish generated datasets.

``evalpack``, ``solve`` and ``publish``.
"""

from pathlib import Path
from typing import Optional

import click

from misata.cli._common import _attestation_data, _load_schema, console, main, print_banner
from misata.cli_output import EXIT_FAILED, EXIT_REFUSED, EXIT_USAGE, emit, fail


@main.command("evalpack")
@click.option("--config", "-c", type=click.Path(exists=True), required=True,
              help="Schema file (misata.yaml format or serialised SchemaConfig JSON/YAML). "
                   "Must declare outcome curves, rate curves, or relationships.")
@click.option("--output-dir", "-o", type=click.Path(), default="./evalpack",
              help="Directory to write the pack to (default: ./evalpack)")
@click.option("--seed", type=int, default=None,
              help="Generation seed (recorded in the manifest for reproducibility)")
@click.option("--rotations", type=click.IntRange(min=1, max=100), default=1, show_default=True,
              help="Databases in the pack, from seeds SEED to SEED+N-1. They share every "
                   "declared answer and differ in every row; a query is scored correct "
                   "only when it matches on all of them.")
def evalpack_cmd(config: str, output_dir: str, seed: Optional[int], rotations: int) -> None:
    """Build a verified evaluation pack: database + question/answer pairs.

    Every expected answer derives from the declared spec (outcome-curve
    targets, allocation plan, rate anchors, FK relationships) and is then
    verified by executing its gold SQL with DuckDB against the written CSVs.
    Questions that fail exact verification are dropped and logged, never
    shipped. Requires: pip install 'misata[evalpack]'

    Example:

        misata evalpack --config misata.yaml -o ./my_pack --seed 42 --rotations 3
    """
    print_banner()
    from misata.evalpack import build_evalpack

    schema_config = _load_schema(config, seed=seed)
    console.print(f"Building evalpack from [cyan]{config}[/cyan] …")
    result = build_evalpack(schema_config, output_dir, rotations=rotations)

    console.print(result.summary())
    emit(output_dir=str(Path(output_dir).resolve()), seeds=result.seeds,
         questions_shipped=len(result.questions), questions_dropped=len(result.dropped),
         all_verified=result.all_verified,
         conformance_warnings=result.conformance_warnings)
    if result.dropped:
        console.print(
            f"[yellow]{len(result.dropped)} candidate(s) failed exact verification "
            f"and were dropped; see manifest.json → dropped_questions.[/yellow]"
        )
    if result.all_verified:
        console.print(
            f"[green]✓ {len(result.questions)} questions shipped, all verified "
            f"independently with DuckDB.[/green]"
        )
        console.print(f"Re-verify any time with: [bold]python {output_dir}/verify.py[/bold]")
        console.print(f"Score a model's SQL with: [bold]python {output_dir}/verify.py "
                      f"--candidates answers.jsonl[/bold]")
    else:
        fail("Pack has no verified questions; check that the schema declares "
             "outcome curves, rate curves, or relationships.", EXIT_FAILED)


@main.command("solve")
@click.option("--config", "-c", "config_path", required=True,
              type=click.Path(exists=True, dir_okay=False),
              help="The solve.yaml: schema, pipeline and targets.")
@click.option("--output-dir", "-o", default=None, type=click.Path(file_okay=False),
              help="Write the closest dataset, the solved spec, the trajectory and a "
                   "certificate here.")
@click.option("--format", "output_format", default="csv", show_default=True,
              type=click.Choice(["csv", "jsonl", "parquet", "duckdb"]),
              help="File format for the written tables.")
@click.option("--max-iterations", type=click.IntRange(1, 1000), default=None,
              help="Override the config's iteration budget.")
def solve_cmd(config_path: str, output_dir: Optional[str], output_format: str,
              max_iterations: Optional[int]) -> None:
    """Move outcome curves until a pipeline's metrics hit their targets.

    Generates from the schema, runs the pipeline (DuckDB SQL or a dbt
    project), compares each metric with its target period by period, and
    adjusts only the curves the targets name as levers. With --output-dir,
    writes the closest dataset, schema.solved.json, solve.json and an
    attestation whose solved periods verify with verify.py.

    Exits 0 when every period is within tolerance, 1 when the run stops
    short (the trajectory says how close it came), 2 for a config it cannot
    use, and 3 when the schema cannot generate.

    Examples:

        misata solve -c solve.yaml

        misata solve -c solve.yaml -o solved --format parquet --json
    """
    from misata.feasibility import InfeasibleSchema
    from misata.solve import SolveError, load_config

    try:
        config = load_config(config_path)
    except SolveError as exc:
        fail(str(exc), EXIT_USAGE)
    if max_iterations is not None:
        config.max_iterations = max_iterations
    try:
        result = config.run()
    except SolveError as exc:
        fail(str(exc), EXIT_USAGE)
    console.print(result.summary(), markup=False, highlight=False)
    data = result.to_dict()
    attestation = None
    if output_dir is not None and result.tables is not None:
        result.write(output_dir, fmt=output_format, source_yaml=config.schema_path)
        attestation = result.attest(output_dir)
        data["attestation"] = _attestation_data(attestation)
        console.print(f"wrote {output_dir} ({attestation.statement['predicate']['result']})",
                      markup=False, highlight=False)
    emit(solve=data)
    if result.reason == "infeasible":
        if result.conflicts:
            raise InfeasibleSchema(result.conflicts)
        fail(result.message, EXIT_REFUSED)
    if not result.converged:
        fail(result.message, EXIT_FAILED)
    if attestation is not None and not attestation.passed:
        fail("the solved dataset did not attest; see data.solve.attestation", EXIT_FAILED)


@main.command("publish")
@click.argument("data_dir", type=click.Path(exists=True, file_okay=False))
@click.option("--hf", "repo_id", required=True, metavar="OWNER/NAME",
              help="The Hugging Face dataset to create or update.")
@click.option("--schema", "-s", "schema_path", type=click.Path(exists=True, dir_okay=False),
              default=None, help="The spec the attestation pins, when it is not in DATA_DIR.")
@click.option("--license", "license_id", default="cc-by-4.0", show_default=True,
              help="Hub licence identifier for the dataset card.")
@click.option("--private", is_flag=True, help="Create the dataset as private.")
@click.option("--allow-fitted", is_flag=True,
              help="Publish `misata mimic` output; the card says it is not anonymous.")
@click.option("--dry-run", is_flag=True,
              help="Verify and write DATASET_CARD.md locally; upload nothing.")
def publish_cmd(data_dir: str, repo_id: str, schema_path: Optional[str], license_id: str,
                private: bool, allow_fitted: bool, dry_run: bool) -> None:
    """Publish a verified dataset or evalpack to the Hugging Face Hub.

    Re-checks every file's SHA-256 and every attested invariant first, and
    uploads nothing unless all of them hold. The upload carries the tables
    (one viewer config per table), the spec, the attestation, verify.py and a
    dataset card generated from them. The token comes from HF_TOKEN or
    `hf auth login`; it is never an option.

    Exits 0 when published (or, with --dry-run, ready), 1 when the data does
    not hold what its attestation says or the Hub refuses, and 2 when
    something is missing.

    Examples:

        misata publish out --hf acme/shop-orders --schema misata.yaml --dry-run

        misata publish pack --hf acme/retail-answer-key --private
    """
    from misata.publish import PublishRefused, prepare_hub_release, publish_to_hub

    try:
        release = prepare_hub_release(data_dir, repo_id, license_id=license_id,
                                      schema_path=schema_path, allow_fitted=allow_fitted)
    except PublishRefused as exc:
        fail(str(exc), EXIT_FAILED if exc.verification_failed else EXIT_USAGE)
    held, total = release.invariants
    console.print(f"verified {release.kind}: {sum(release.rows.values()):,} rows in "
                  f"{len(release.rows)} table(s), {held} of {total} invariants hold",
                  markup=False, highlight=False)
    data = release.to_dict()
    if dry_run:
        card = release.write_card()
        console.print(f"dry run: wrote {card}; would upload {len(data['files'])} file(s) "
                      f"to {repo_id}", markup=False, highlight=False)
        emit(publish={**data, "card": str(card), "dry_run": True})
        return
    try:
        url = publish_to_hub(release, private=private)
    except ImportError as exc:
        fail(str(exc), EXIT_USAGE)
    except PublishRefused as exc:
        fail(str(exc), EXIT_FAILED)
    console.print(f"published {url}", markup=False, highlight=False)
    emit(publish={**data, "url": url, "dry_run": False})
