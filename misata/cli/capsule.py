"""The ``capsule`` command group: create, inspect and install domain capsules.
"""

from pathlib import Path
from typing import Optional

import click
import pandas as pd

from misata.cli._common import console, main
from misata.cli_output import EXIT_USAGE, fail


@main.group("capsule")
def capsule_group() -> None:
    """Create, inspect, and use domain vocabulary capsules.

    A capsule is one shareable JSON file of domain vocabularies. Mine one
    from example CSVs (no LLM needed), or generate one with an LLM once and
    use it deterministically forever:

        misata capsule create --domain veterinary --from-csv ./samples/
        misata generate --story "a vet clinic..." --capsule veterinary.capsule.json
    """


@capsule_group.command("create")
@click.option("--domain", required=True, help="Domain name for the capsule (e.g. veterinary).")
@click.option("--from-csv", "csv_path", type=click.Path(exists=True), default=None,
              help="CSV file or directory of CSVs to mine vocabularies from (no LLM).")
@click.option("--vocab", "vocab_names", multiple=True,
              help="Vocabulary names to generate via LLM/curated pools (repeatable).")
@click.option("--from-wikidata", "wikidata_topic", default=None,
              help="Fetch real entity names from Wikidata for --column (topic search, "
                   "e.g. 'watch'). Network runs ONCE here; generation stays offline.")
@click.option("--wikidata-class", "wikidata_qid", default=None,
              help="Explicit Wikidata class QID (skips topic search), e.g. Q178794.")
@click.option("--column", "wikidata_column", default=None,
              help="Schema column the Wikidata values feed (e.g. model).")
@click.option("--conditional-by", "conditional_pid", default=None,
              help="Wikidata property PID to group by (P176 = manufacturer) → parent→child map.")
@click.option("--parent-column", "parent_column", default=None,
              help="Schema column the conditional parent feeds (e.g. brand).")
@click.option("--output", "-o", type=click.Path(), default=None,
              help="Output path (default: <domain>.capsule.json).")
def capsule_create(domain: str, csv_path: str, vocab_names: tuple,
                   wikidata_topic: Optional[str], wikidata_qid: Optional[str],
                   wikidata_column: Optional[str], conditional_pid: Optional[str],
                   parent_column: Optional[str], output: str) -> None:
    """Create a capsule from CSVs, named vocabularies, and/or Wikidata."""
    from misata.capsules import (
        capsule_from_dataframes,
        capsule_from_llm,
        merge_into,
        save_capsule,
    )
    from misata.domain_capsule import DomainCapsule

    capsule = DomainCapsule(domain=domain)
    if wikidata_topic or wikidata_qid:
        if not wikidata_column:
            fail("--from-wikidata needs --column (the schema column it feeds).", EXIT_USAGE)
        from misata.wikidata import capsule_from_wikidata
        wd = capsule_from_wikidata(
            domain=domain,
            column=wikidata_column,
            topic=wikidata_topic,
            class_qid=wikidata_qid,
            conditional_property=conditional_pid,
            parent_column=parent_column,
        )
        capsule = merge_into(capsule, wd)
        console.print(f"🌐 Wikidata vocabulary fetched for [cyan]{wikidata_column}[/cyan]")
    if csv_path:
        path = Path(csv_path)
        files = sorted(path.glob("*.csv")) if path.is_dir() else [path]
        frames = {f.stem: pd.read_csv(f) for f in files}
        capsule = merge_into(capsule, capsule_from_dataframes(domain, frames))
    if vocab_names:
        capsule = merge_into(capsule, capsule_from_llm(domain, list(vocab_names)))
    if not capsule.vocabularies:
        fail("No vocabularies produced; pass --from-csv and/or --vocab.", EXIT_USAGE)

    out = Path(output) if output else Path(f"{domain}.capsule.json")
    save_capsule(capsule, out)
    console.print(f"[green]✓[/green] Capsule written to [cyan]{out}[/cyan]")
    for name, values in sorted(capsule.vocabularies.items()):
        console.print(f"  [bold]{name}[/bold]: {len(values)} values")


@capsule_group.command("show")
@click.argument("capsule_path", type=click.Path(exists=True))
def capsule_show(capsule_path: str) -> None:
    """Summarise a capsule file: vocabularies, sizes, provenance."""
    from misata.capsules import load_capsule

    capsule = load_capsule(capsule_path)
    console.print(f"[bold]Domain:[/bold] {capsule.domain}   [bold]Locale:[/bold] {capsule.locale}")
    for name, values in sorted(capsule.vocabularies.items()):
        provs = capsule.provenance.get(name, [])
        source = provs[0].source_name if provs else "unknown"
        preview = ", ".join(map(str, values[:4]))
        console.print(f"  [bold]{name}[/bold] ({len(values)} values, from {source}): {preview}…")
    for child, spec in sorted(capsule.conditional_vocabularies.items()):
        n_parents = len(spec.get("map", {}))
        console.print(
            f"  [bold]{child}[/bold] conditioned on [bold]{spec.get('parent')}[/bold] "
            f"({n_parents} parent groups)"
        )


@capsule_group.command("registry")
def capsule_registry_list() -> None:
    """List the curated capsules bundled with Misata."""
    from misata.capsule_registry import REGISTRY_INDEX
    for name, entry in sorted(REGISTRY_INDEX.items()):
        console.print(f"  [bold cyan]{name}[/bold cyan]: {entry['description']}")
    console.print("\nInstall one for editing with: [bold]misata capsule install <name>[/bold]")
    console.print("Matching schemas attach these automatically at generation time.")


@capsule_group.command("install")
@click.argument("name")
def capsule_install(name: str) -> None:
    """Copy a bundled registry capsule to ~/.misata/capsules for editing."""
    from misata.capsule_registry import install_capsule, registry_names
    try:
        dest = install_capsule(name)
    except KeyError:
        fail(f"Unknown capsule {name!r}. Available: {', '.join(registry_names())}", EXIT_USAGE)
    console.print(f"[green]✓[/green] Installed to [cyan]{dest}[/cyan]")
    console.print(f"Use it with: [bold]misata generate --story ... --capsule {dest}[/bold]")
