"""Write generated raw tables where a dbt project reads them.

A table declared under ``sources:`` is read by ``source('shop', 'orders')``
from ``<database>.<schema>.<identifier>``, where the schema defaults to the
source's name and the identifier to the table's name. Misata puts each
generated source table there in one of two ways:

**As a seed** (the default). The table is written to the seeds directory as
``<identifier>.csv`` and configured in ``_misata_sources.yml`` beside it::

    seeds:
      - name: raw_customers
        config:
          schema: raw                 # the source's schema
          alias: raw_customers        # the source's identifier
          meta: {misata_source: shop.customers}

dbt's default ``generate_schema_name`` would load that seed into
``<target schema>_raw``, not ``raw``, so Misata also writes
``misata_source_schema.sql`` into the project's first macro path. It keeps the
schema verbatim for seeds that carry ``meta.misata_source`` and calls dbt's own
default for everything else, so no model moves. A project that already
defines ``generate_schema_name`` keeps it, and the command says so.

dbt does not know that a seed feeds a source, so ``dbt build`` on an empty
warehouse may test a source before its seed is loaded: run ``dbt seed`` first.

**Into a database schema** (``--target-schema``). The tables are inserted into
``<schema>.<identifier>`` of a DuckDB or Postgres database by the same writer
``misata.seed_database`` uses, in one transaction, and dbt reads them as it
would in production. A table that already has rows is refused unless the
caller passes ``replace=True`` (``--truncate``), which empties it first.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

import yaml

from misata.exceptions import ConfigurationError

if TYPE_CHECKING:
    import pandas as pd

    from misata.dbt import DbtProjectInfo
    from misata.dbt.contract import ContractReport
    from misata.schema import SchemaConfig

SOURCE_SEED_PROPERTIES = "_misata_sources.yml"
SCHEMA_MACRO = "misata_source_schema.sql"

_MACRO = """\
{#- Written by `misata dbt-seed`. A seed generated for a dbt source carries
    meta.misata_source and lands in exactly the schema that source reads.
    Every other node is named by dbt's own default. -#}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {%- if custom_schema_name is not none
          and node.resource_type == 'seed'
          and node.config.meta.get('misata_source') -%}
        {{ custom_schema_name | trim }}
    {%- else -%}
        {{ default__generate_schema_name(custom_schema_name, node) }}
    {%- endif -%}
{%- endmacro %}
"""

_OWN_MACRO = re.compile(r"\{%-?\s*macro\s+generate_schema_name\s*\(")


@dataclass
class SeedPlacement:
    """What writing source tables as seeds put where."""

    properties: Optional[Path] = None
    macro: Optional[Path] = None
    #: The project's own ``generate_schema_name``, left in place.
    project_macro: Optional[Path] = None
    notes: List[str] = field(default_factory=list)


def project_schema_macro(project: "DbtProjectInfo") -> Optional[Path]:
    """A ``generate_schema_name`` macro the project defines or an installed package ships.

    The project's macro paths are searched first, then ``dbt_packages`` (or
    the project's ``packages-install-path``).
    """
    roots = [project.project_root / base for base in project.macro_paths]
    roots.append(project.project_root / _packages_path(project))
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.sql")):
            if path.name != SCHEMA_MACRO and _OWN_MACRO.search(path.read_text(encoding="utf-8")):
                return path
    return None


def _packages_path(project: "DbtProjectInfo") -> str:
    """Where ``dbt deps`` installs packages for this project."""
    config = project.project_root / "dbt_project.yml"
    try:
        data = yaml.safe_load(config.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        data = {}
    return str(data.get("packages-install-path") or "dbt_packages")


#: The first line of each file ``write_source_seed_config`` writes.
_PROPERTIES_HEADER = "# Written by `misata dbt-seed`"
_MACRO_HEADER = "{#- Written by `misata dbt-seed`"


def remove_source_seed_config(seeds_dir: Path, project: "DbtProjectInfo") -> List[Path]:
    """Remove the seed configuration a seeds-mode run wrote, and nothing else.

    Writing sources into a database schema makes ``_misata_sources.yml`` and
    the schema macro stale: their seeds would load the same tables a second
    time. Only files that start with the header Misata writes are removed.
    """
    candidates = [seeds_dir / SOURCE_SEED_PROPERTIES]
    candidates += [project.project_root / base / SCHEMA_MACRO for base in project.macro_paths]
    removed = []
    for path in candidates:
        if not path.is_file():
            continue
        head = path.read_text(encoding="utf-8").lstrip()
        if head.startswith(_PROPERTIES_HEADER) or head.startswith(_MACRO_HEADER):
            path.unlink()
            removed.append(path)
    return removed


def source_seed_properties(report: "ContractReport", tables: List[str]) -> str:
    """``_misata_sources.yml``: each source seed's schema, alias and origin."""
    seeds = []
    for table in tables:
        placement = report.placements[table]
        config: Dict[str, Any] = {"alias": placement.identifier}
        if placement.schema:
            config["schema"] = placement.schema
        if placement.database:
            config["database"] = placement.database
        config["meta"] = {"misata_source": f"{placement.source_name}.{placement.name}"}
        seeds.append({
            "name": table,
            "description": (f"Generated by misata dbt-seed for "
                            f"source('{placement.source_name}', '{placement.name}')."),
            "config": config,
        })
    header = ("# Written by `misata dbt-seed`: the seeds generated for this project's\n"
              "# sources, each loaded where its source reads it.\n")
    body: str = yaml.safe_dump({"version": 2, "seeds": seeds}, sort_keys=False)
    return header + body


def write_source_seed_config(report: "ContractReport", tables: List[str],
                             seeds_dir: Path, project: "DbtProjectInfo") -> SeedPlacement:
    """Configure the source tables written as seeds to land where dbt reads them."""
    out = SeedPlacement()
    if not tables:
        return out
    out.properties = seeds_dir / SOURCE_SEED_PROPERTIES
    out.properties.write_text(source_seed_properties(report, tables), encoding="utf-8")
    own = project_schema_macro(project)
    if own is not None:
        out.project_macro = own
        out.notes.append(
            f"{own.relative_to(project.project_root).as_posix()} defines generate_schema_name, "
            f"so it "
            f"decides the schema each source seed loads into. It must return the custom "
            f"schema unchanged for seeds whose meta has misata_source.")
        return out
    macro_dir = project.project_root / project.macro_paths[0]
    macro_dir.mkdir(parents=True, exist_ok=True)
    out.macro = macro_dir / SCHEMA_MACRO
    out.macro.write_text(_MACRO, encoding="utf-8")
    return out


# --------------------------------------------------------------------------- #
# Writing into a database schema
# --------------------------------------------------------------------------- #


def write_tables_to_schema(
    tables: Dict[str, "pd.DataFrame"],
    db_url: str,
    schema: str,
    report: "ContractReport",
    config: "SchemaConfig",
    *,
    replace: bool = False,
) -> Dict[str, int]:
    """Insert each generated source table into ``<schema>.<identifier>``.

    The tables go through :func:`misata.db.insert_tables`: one transaction
    covers every table, so on any error nothing is written; parents are
    filled before children; a missing table is created from ``config`` (its
    keys and types) and the schema with it. A table that already has rows is
    refused unless ``replace`` is true, which empties the tables first
    (``truncate`` in :func:`misata.db.seed_database`): ``--truncate`` on the
    command line, never implied.

    Returns:
        Rows written per relation, keyed ``schema.identifier``.

    Raises:
        ConfigurationError: A table has rows and ``replace`` is false, or the
            URL is not DuckDB or Postgres. Nothing is written.
    """
    from misata._dbconn import url_dialect
    from misata.db import insert_tables

    if url_dialect(db_url) not in ("duckdb", "postgres"):
        raise ConfigurationError(
            f"--target-schema writes to DuckDB or Postgres, not {db_url.split(':', 1)[0]!r}")
    names = {table: report.placements[table].identifier
             for table in tables if table in report.placements}
    given = {table: tables[table] for table in names}
    try:
        seeded = insert_tables(given, db_url, config, create=True, truncate=replace,
                               allow_untranslated=True, db_schema=schema, table_names=names)
    except ConfigurationError as exc:
        if "already have rows" not in str(exc):
            raise
        raise ConfigurationError(
            f"{str(exc).split('. Pass')[0]} in schema {schema!r}. Pass --truncate to "
            f"empty them first; nothing was written.") from exc
    return {f"{schema}.{names[table]}": count for table, count in seeded.table_rows.items()}
