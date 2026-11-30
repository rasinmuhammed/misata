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
    "CoherenceFinding", "Column", "Constraint", "CsvValidationReport", "DbtDuckDBRunner",
    "DetectionReport", "DocumentTemplate", "FidelityReport", "GroupShares", "HubRelease",
    "IntegrityReport", "LLMSchemaGenerator", "OutcomeCurve", "OutcomeCurveBuilder",
    "PrivacyReport", "Process", "PythonRunner", "RateCurve", "RateCurveBuilder", "Relationship",
    "SQLRunner", "SolveResult", "Table", "Target", "ValidationReport", "WaterfallIdentity",
    "apply_preset", "build_evalpack", "conformance_preview", "decode_json_columns", "enrich_text",
    "fidelity_report", "from_django", "generate_diff", "generate_documents", "generate_more",
    "generate_timeseries", "json_schema", "list_document_templates", "mimic",
    "prepare_hub_release", "preview", "privacy_report", "process_audit", "publish_to_hub",
    "save_yaml_schema", "schema_from_sqlalchemy", "seed_database_sqlalchemy",
    "seed_from_sqlalchemy_models", "simulate_process", "solve", "spark", "story_audit", "to_arrow",
    "to_duckdb", "to_jsonl", "to_parquet", "to_polars", "to_seed_sql", "to_sql", "to_xes",
    "validate_csv", "validate_domain", "validate_schema", "verify_integrity",
]

if TYPE_CHECKING:
    from misata._oneliners import preview, generate_more, enrich_text, generate_diff
    from misata.profiler import mimic
    from misata.django_import import from_django
    from misata.solve import solve, SolveResult, Target, SQLRunner, PythonRunner, DbtDuckDBRunner
    from misata.schema import (
        Column, Constraint, GroupShares, OutcomeCurve, Process, RateCurve, Relationship, Table,
        WaterfallIdentity,
    )
    from misata.outcome_builder import OutcomeCurveBuilder, RateCurveBuilder
    from misata.conformance import conformance_preview
    from misata.story_parser import DetectionReport
    from misata.llm_parser import LLMSchemaGenerator
    from misata.presets import apply_preset
    from misata.yaml_schema import save_yaml_schema, json_schema
    from misata.validation import validate_schema, validate_csv, CsvValidationReport
    from misata.validator import validate as validate_domain, ValidationReport
    from misata.compat import verify_integrity, IntegrityReport
    from misata.coherence import story_audit, CoherenceFinding
    from misata.fidelity import fidelity_report, FidelityReport, privacy_report, PrivacyReport
    from misata.process import simulate_process, process_audit, to_xes
    from misata.timeseries import generate_timeseries
    from misata.documents import DocumentTemplate, generate_documents, list_document_templates
    from misata.evalpack import build_evalpack
    from misata.export import (
        to_parquet, to_duckdb, to_jsonl, to_polars, to_sql, to_seed_sql, to_arrow,
        decode_json_columns,
    )
    from misata.db import seed_database_sqlalchemy, seed_from_sqlalchemy_models
    from misata.introspect import schema_from_sqlalchemy
    from misata.publish import HubRelease, prepare_hub_release, publish_to_hub
    from misata import spark as spark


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
