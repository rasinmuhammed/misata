"""The three tiers of Misata's public API.

``CORE`` is ``misata.__all__``: the names a program needs to generate, load,
verify and extend, plus their return types and errors. Their signatures are
held stable.

``EXPERIMENTAL`` is ``misata.experimental``: documented entry points and
types whose signatures may still change between minor releases.

``INTERNAL`` names are implementation details still reachable at their
defining modules. They are listed here because earlier releases exported
them from the package root, where they keep resolving with a
``MisataDeprecationWarning``.

Each non-core entry maps a name to ``(module, attribute)``. A module of
``"misata"`` marks a submodule of the package, which stays an attribute of
the package itself. This module holds data only and imports nothing, so
``import misata`` stays cheap.
"""

from typing import Dict, Tuple


def _at(module: str, *names: str) -> Dict[str, Tuple[str, str]]:
    return {name: (module, name) for name in names}


#: ``misata.__all__``, in the order of the jobs they serve.
CORE: Tuple[str, ...] = (
    # Generate
    "generate", "generate_from_schema", "generate_stream",
    # Specs
    "parse", "load_schema", "from_ddl", "explain", "SchemaConfig",
    # Databases
    "seed_database", "schema_from_db",
    # Verify
    "attest", "check", "fingerprint", "realism_report", "coherence_audit",
    # Extend
    "generator",
    # Return types
    "SentenceResult", "Explanation", "Attestation", "CheckReport", "RealismReport",
    "CoherenceReport", "SeedReport", "GenContext",
    # Errors
    "MisataError", "MisataWarning", "SchemaValidationError", "InfeasibleSchema",
    "ConformanceWarning", "AttestationError",
)

#: ``misata.experimental``: name -> (module, attribute).
EXPERIMENTAL: Dict[str, Tuple[str, str]] = {
    **_at("misata._oneliners", "preview", "generate_more", "enrich_text", "generate_diff"),
    **_at("misata.profiler", "mimic"),
    **_at("misata.django_import", "from_django"),
    **_at("misata.solve", "solve", "SolveResult", "Target", "SQLRunner", "PythonRunner",
          "DbtDuckDBRunner"),
    **_at("misata.schema", "Column", "Constraint", "GroupShares", "OutcomeCurve", "Process",
          "RateCurve", "Relationship", "Table", "WaterfallIdentity"),
    **_at("misata.outcome_builder", "OutcomeCurveBuilder", "RateCurveBuilder"),
    **_at("misata.conformance", "conformance_preview"),
    **_at("misata.story_parser", "DetectionReport"),
    **_at("misata.llm_parser", "LLMSchemaGenerator"),
    **_at("misata.presets", "apply_preset"),
    **_at("misata.yaml_schema", "save_yaml_schema", "json_schema"),
    **_at("misata.validation", "validate_schema", "validate_csv", "CsvValidationReport"),
    "validate_domain": ("misata.validator", "validate"),
    **_at("misata.validator", "ValidationReport"),
    **_at("misata.compat", "verify_integrity", "IntegrityReport"),
    **_at("misata.coherence", "story_audit", "CoherenceFinding"),
    **_at("misata.fidelity", "fidelity_report", "FidelityReport", "privacy_report",
          "PrivacyReport"),
    **_at("misata.process", "simulate_process", "process_audit", "to_xes"),
    **_at("misata.timeseries", "generate_timeseries"),
    **_at("misata.documents", "DocumentTemplate", "generate_documents",
          "list_document_templates"),
    **_at("misata.evalpack", "build_evalpack"),
    **_at("misata.export", "to_parquet", "to_duckdb", "to_jsonl", "to_polars", "to_sql",
          "to_seed_sql", "to_arrow", "decode_json_columns"),
    **_at("misata.db", "seed_database_sqlalchemy", "seed_from_sqlalchemy_models"),
    **_at("misata.introspect", "schema_from_sqlalchemy"),
    **_at("misata.publish", "HubRelease", "prepare_hub_release", "publish_to_hub"),
    **_at("misata", "spark"),
    **_at("misata.db", "insert_tables"),
    **_at("misata.sqlcheck", "SchemaReport"),
    **_at("misata.dbt.contract", "read_project", "ContractReport"),
}

#: Experimental names that never lived at the package root, so the root does
#: not resolve them and the changelog does not list them as moved.
NOT_AT_ROOT = frozenset({"insert_tables", "SchemaReport", "read_project", "ContractReport"})

#: Former top-level names now read from their defining modules.
INTERNAL: Dict[str, Tuple[str, str]] = {
    **_at("misata.compat", "from_dict_schema"),
    **_at("misata.yaml_schema", "load_yaml_schema", "MISATA_YAML_TEMPLATE", "JSON_SCHEMA_URL"),
    **_at("misata.plugins", "register_generator"),
    **_at("misata.schema", "NoiseConfig", "RealismConfig", "ScenarioEvent"),
    **_at("misata.simulator", "DataSimulator", "GenerationResult"),
    **_at("misata.engines", "FactEngine"),
    **_at("misata.story_parser", "StoryParser"),
    **_at("misata.profiler", "DataProfiler"),
    **_at("misata.presets", "PRESETS"),
    **_at("misata.context", "GenerationContext"),
    **_at("misata.errors", "ColumnGenerationError", "ConfigurationError", "ExportError",
          "LLMError"),
    **_at("misata.validation", "validate_data"),
    **_at("misata.conformance", "ConformancePreview", "CurvePreview", "PeriodPreview"),
    **_at("misata.evalpack", "EvalPackResult", "EvalQuestion"),
    **_at("misata.timeseries", "TimeSeriesConfig", "TimeSeriesGenerator", "Trend",
          "Seasonality", "Anomaly"),
    **_at("misata.generators", "TextGenerator"),
    **_at("misata.generators.base", "BaseGenerator", "IntegerGenerator", "FloatGenerator",
          "BooleanGenerator", "CategoricalGenerator", "DateGenerator", "ForeignKeyGenerator",
          "GeneratorFactory", "ConditionalCategoricalGenerator", "CONDITIONAL_LOOKUPS",
          "create_conditional_generator"),
    **_at("misata.constraints", "BaseConstraint", "SumConstraint", "RangeConstraint",
          "UniqueConstraint", "NotNullConstraint", "RatioConstraint", "ConstraintEngine",
          "InequalityConstraint", "ColumnRangeConstraint"),
    **_at("misata.smart_values", "SmartValueGenerator"),
    **_at("misata.noise", "NoiseInjector", "add_noise"),
    **_at("misata.customization", "Customizer", "ColumnOverride"),
    **_at("misata.quality", "DataQualityChecker", "check_quality"),
    **_at("misata.profiles", "DistributionProfile", "get_profile", "list_profiles",
          "generate_with_profile"),
    **_at("misata.recipes", "RecipeSpec", "RunManifest", "load_recipe"),
    **_at("misata.reporting", "build_oracle_report", "DataCard", "FidelityChecker",
          "GenerationReportBundle", "PrivacyAnalyzer", "analyze_generation"),
    **_at("misata.workflows", "WORKFLOW_PRESETS", "WorkflowEngine"),
    **_at("misata.assets", "AssetStore", "KaggleAssetIngestor", "KaggleDatasetDescriptor",
          "LicensePolicy"),
    **_at("misata.domain_capsule", "AssetProvenance", "DomainCapsule", "VocabularyAsset"),
    **_at("misata.vocabulary", "SemanticVocabularyGenerator"),
    **_at("misata.vocab_validator", "validate_vocabulary", "ValidationResult"),
    **_at("misata.capsule_registry", "install_capsule", "load_registry_capsule",
          "registry_names"),
    **_at("misata.templates.library", "load_template", "list_templates"),
    **_at("misata.kaggle_integration", "enrich_from_kaggle", "kaggle_find", "kaggle_status",
          "detect_column_assets", "EnrichmentResult"),
    "ingest_csv_vocab": ("misata.kaggle_integration", "ingest_csv"),
    **_at("misata.db", "load_tables_from_db"),
    **_at("misata.locales", "detect_locale", "detect_locale_from_story", "get_locale_pack",
          "LocaleRegistry", "LOCALE_PACKS"),
    **_at("misata.locales.packs", "LocalePack"),
}
