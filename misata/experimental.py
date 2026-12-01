"""Documented entry points whose signatures may still change.

Everything here works and is tested; what is not settled is the shape of the
call. A minor release may rename a parameter or change a return type here,
with a note in the changelog, while ``misata.__all__`` stays fixed::

    import misata.experimental as mx

    twin = mx.mimic("orders.csv", seed=42)
    result = mx.solve(schema, runner, targets)

Names are imported the first time they are read, so importing this module
costs no more than ``import misata``.
"""

import importlib
from typing import TYPE_CHECKING, Any, List

from misata._tiers import EXPERIMENTAL

#: ``misata._tiers.EXPERIMENTAL`` in sorted order, spelled out so static tools read it.
__all__ = [
    "CoherenceFinding", "Column", "Constraint", "ContractReport", "CsvValidationReport",
    "DbtDuckDBRunner",
    "DetectionReport", "DocumentTemplate", "FidelityReport", "GroupShares", "HubRelease",
    "IntegrityReport", "LLMSchemaGenerator", "OutcomeCurve", "OutcomeCurveBuilder",
    "PrivacyReport", "Process", "PythonRunner", "RateCurve", "RateCurveBuilder", "Relationship",
    "SQLRunner", "SchemaReport", "SolveResult", "Table", "Target", "ValidationReport",
    "WaterfallIdentity",
    "apply_preset", "build_evalpack", "conformance_preview", "decode_json_columns", "enrich_text",
    "fidelity_report", "from_django", "generate_diff", "generate_documents", "generate_more",
    "generate_timeseries", "insert_tables", "json_schema", "list_document_templates", "mimic",
    "prepare_hub_release", "preview", "privacy_report", "process_audit", "publish_to_hub",
    "read_project",
    "save_yaml_schema", "schema_from_sqlalchemy", "seed_database_sqlalchemy",
    "seed_from_sqlalchemy_models", "simulate_process", "solve", "spark", "story_audit", "to_arrow",
    "to_duckdb", "to_jsonl", "to_parquet", "to_polars", "to_seed_sql", "to_sql", "to_xes",
    "validate_csv", "validate_domain", "validate_schema", "verify_integrity",
]

if TYPE_CHECKING:
    from misata import spark as spark
    from misata._oneliners import enrich_text, generate_diff, generate_more, preview
    from misata.coherence import CoherenceFinding, story_audit
    from misata.compat import IntegrityReport, verify_integrity
    from misata.conformance import conformance_preview
    from misata.db import insert_tables, seed_database_sqlalchemy, seed_from_sqlalchemy_models
    from misata.dbt.contract import ContractReport, read_project
    from misata.sqlcheck import SchemaReport
    from misata.django_import import from_django
    from misata.documents import DocumentTemplate, generate_documents, list_document_templates
    from misata.evalpack import build_evalpack
    from misata.export import (
        decode_json_columns,
        to_arrow,
        to_duckdb,
        to_jsonl,
        to_parquet,
        to_polars,
        to_seed_sql,
        to_sql,
    )
    from misata.fidelity import FidelityReport, PrivacyReport, fidelity_report, privacy_report
    from misata.introspect import schema_from_sqlalchemy
    from misata.llm_parser import LLMSchemaGenerator
    from misata.outcome_builder import OutcomeCurveBuilder, RateCurveBuilder
    from misata.presets import apply_preset
    from misata.process import process_audit, simulate_process, to_xes
    from misata.profiler import mimic
    from misata.publish import HubRelease, prepare_hub_release, publish_to_hub
    from misata.schema import (
        Column,
        Constraint,
        GroupShares,
        OutcomeCurve,
        Process,
        RateCurve,
        Relationship,
        Table,
        WaterfallIdentity,
    )
    from misata.solve import DbtDuckDBRunner, PythonRunner, SolveResult, SQLRunner, Target, solve
    from misata.story_parser import DetectionReport
    from misata.timeseries import generate_timeseries
    from misata.validation import CsvValidationReport, validate_csv, validate_schema
    from misata.validator import ValidationReport
    from misata.validator import validate as validate_domain
    from misata.yaml_schema import json_schema, save_yaml_schema


def __getattr__(name: str) -> Any:
    """Import an experimental name the first time it is read."""
    target = EXPERIMENTAL.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module, attribute = target
    value = getattr(importlib.import_module(module), attribute)
    globals()[name] = value
    return value


def __dir__() -> List[str]:
    """The experimental names and module dunders."""
    return sorted({name for name in globals() if name.startswith("__")} | set(__all__))
