"""Helpers the Python API, the CLI and the MCP server share.

Each entry point reaches these from here rather than from another entry
point's module, so none of them has to import the others. Nothing heavy is
imported at module level.
"""

from typing import TYPE_CHECKING, Any, Dict, Iterable, Set, Tuple

if TYPE_CHECKING:
    from misata.schema import SchemaConfig


def collect_batches(batches: Iterable[Tuple[str, Any]]) -> Dict[str, Any]:
    """Assemble ``(table, batch)`` pairs into whole tables.

    Batches are collected and concatenated once per table: concatenating on
    every batch would copy the growing table each time, which makes a large
    in-memory build quadratic in its row count.
    """
    import pandas as pd

    parts: Dict[str, list] = {}
    for name, batch in batches:
        parts.setdefault(name, []).append(batch)
    return {name: (chunks[0] if len(chunks) == 1
                   else pd.concat(chunks, ignore_index=True))
            for name, chunks in parts.items()}


def attach_capsule(schema: "SchemaConfig", capsule_path: str) -> None:
    """Point the schema's realism config at a capsule file (see misata.capsules)."""
    from misata.schema import RealismConfig

    if schema.realism is None:
        object.__setattr__(schema, "realism", RealismConfig())
    object.__setattr__(schema.realism, "capsule_file", str(capsule_path))


def prune_config_for_skip(
    config: "SchemaConfig", skip: Set[str],
) -> Tuple["SchemaConfig", Set[str]]:
    """Remove skipped tables from a schema, with every table that depends on them.

    A kept child of a skipped parent is skipped too, transitively: its
    foreign key would have no generated parent rows to resolve against.

    Returns ``(pruned_config, effective_skip)``, where ``effective_skip``
    includes the cascaded children so the caller can say why they were left out.
    """
    from misata.schema import SchemaConfig

    effective = set(skip)
    changed = True
    while changed:
        changed = False
        for rel in config.relationships:
            if rel.parent_table in effective and rel.child_table not in effective:
                effective.add(rel.child_table)
                changed = True

    kept = [t for t in config.tables if t.name not in effective]
    kept_names = {t.name for t in kept}
    pruned = SchemaConfig(
        name=config.name,
        description=getattr(config, "description", ""),
        tables=kept,
        columns={k: v for k, v in config.columns.items() if k in kept_names},
        relationships=[
            r for r in config.relationships
            if r.parent_table in kept_names and r.child_table in kept_names
        ],
        seed=getattr(config, "seed", 42),
    )
    # The DDL describes the whole schema, so the subset keeps only what the
    # DDL could not translate about its own tables.
    from misata.sqlcheck import SchemaReport

    pruned.report = SchemaReport([item for item in config.report.untranslated
                                  if item.table in kept_names])
    return pruned, effective
