"""Build a Misata schema from a dbt project's declared contract.

The reader lives in :mod:`misata.dbt.contract`; this module keeps its earlier
import path working::

    from misata.dbt_import import build_schema_from_dbt_project
    schema, report = build_schema_from_dbt_project(Path("~/my-dbt-repo"))
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Optional, Tuple

from misata.dbt.contract import (
    ContractReport,
    DbtColumnSpec,
    DbtEntitySpec,
    DbtEntityTest,
    apply_date_only_columns,
    build_schema_from_dbt,
    parse_dbt_properties,
    read_project,
)

if TYPE_CHECKING:
    from misata.schema import SchemaConfig

#: The report :func:`build_schema_from_dbt_project` returns.
DbtImportReport = ContractReport

__all__ = [
    "DbtColumnSpec",
    "DbtEntitySpec",
    "DbtEntityTest",
    "DbtImportReport",
    "apply_date_only_columns",
    "build_schema_from_dbt",
    "build_schema_from_dbt_project",
    "parse_dbt_properties",
]


def build_schema_from_dbt_project(
    project_dir: Optional[Path] = None,
    *,
    rows: int = 200,
    seed: int = 42,
    target: str = "auto",
) -> Tuple["SchemaConfig", ContractReport]:
    """Read a dbt project's properties YAML into a schema of its seeds and sources.

    Raises ``FileNotFoundError`` if no ``dbt_project.yml`` is found, and
    ``ValueError`` if the project declares no seed or source columns.
    """
    return read_project(project_dir, rows=rows, seed=seed, target=target, use_manifest=False)
