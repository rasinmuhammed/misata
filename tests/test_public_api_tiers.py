"""The public API in three tiers: core at the top level, the rest at its new home.

Core names are ``misata.__all__`` and read silently. Experimental names live
in ``misata.experimental``; internal names live at their defining modules.
Reading either at the top level still returns the same object, with one
``MisataDeprecationWarning`` per name per process naming where it lives now.
"""

from __future__ import annotations

import ast
import importlib
import json
import pickle
import re
import subprocess
import sys
import types
import warnings
from pathlib import Path

import pytest

import misata
from misata._tiers import CORE, EXPERIMENTAL, INTERNAL, NOT_AT_ROOT
from misata.errors import MisataDeprecationWarning

#: Experimental entries that are submodules of the package rather than names
#: defined in one; a submodule stays an attribute of the package.
_SUBMODULES = {name for name, (module, _) in EXPERIMENTAL.items() if module == "misata"}
_MOVED_EXPERIMENTAL = sorted(set(EXPERIMENTAL) - _SUBMODULES - NOT_AT_ROOT)

#: Every name the package root exported, or defined publicly, before the API was tiered.
_FORMER = frozenset({
    "Anomaly", "AssetProvenance", "AssetStore", "Attestation", "AttestationError",
    "BaseConstraint", "BaseGenerator", "BooleanGenerator", "CONDITIONAL_LOOKUPS",
    "CategoricalGenerator", "CheckReport", "CoherenceFinding", "CoherenceReport", "Column",
    "ColumnGenerationError", "ColumnOverride", "ColumnRangeConstraint",
    "ConditionalCategoricalGenerator", "ConfigurationError", "ConformancePreview",
    "ConformanceWarning", "Constraint", "ConstraintEngine", "CsvValidationReport",
    "CurvePreview", "Customizer", "DataCard", "DataProfiler", "DataQualityChecker",
    "DataSimulator", "DateGenerator", "DbtDuckDBRunner", "DetectionReport",
    "DistributionProfile", "DocumentTemplate", "DomainCapsule", "EnrichmentResult",
    "EvalPackResult", "EvalQuestion", "Explanation", "ExportError", "FactEngine",
    "FidelityChecker", "FidelityReport", "FloatGenerator", "ForeignKeyGenerator",
    "GenContext", "GenerationContext", "GenerationReportBundle", "GenerationResult",
    "GeneratorFactory", "GroupShares", "HubRelease", "InequalityConstraint",
    "IntegerGenerator", "IntegrityReport", "JSON_SCHEMA_URL", "KaggleAssetIngestor",
    "KaggleDatasetDescriptor", "LLMError", "LLMSchemaGenerator", "LOCALE_PACKS",
    "LicensePolicy", "LocalePack", "LocaleRegistry", "MISATA_YAML_TEMPLATE", "MisataError",
    "MisataWarning", "NoiseConfig", "NoiseInjector", "NotNullConstraint", "OutcomeCurve",
    "OutcomeCurveBuilder", "PRESETS", "PeriodPreview", "PrivacyAnalyzer", "PrivacyReport",
    "Process", "PythonRunner", "RangeConstraint", "RateCurve", "RateCurveBuilder",
    "RatioConstraint", "RealismConfig", "RealismReport", "RecipeSpec", "Relationship",
    "RunManifest", "SQLRunner", "ScenarioEvent", "SchemaConfig", "SchemaValidationError",
    "Seasonality", "SeedReport", "SemanticVocabularyGenerator", "SmartValueGenerator",
    "SolveResult", "StoryParser", "SumConstraint", "Table", "Target", "TextGenerator",
    "TimeSeriesConfig", "TimeSeriesGenerator", "Trend", "UniqueConstraint",
    "ValidationReport", "ValidationResult", "VocabularyAsset", "WORKFLOW_PRESETS",
    "WaterfallIdentity", "WorkflowEngine", "add_noise", "analyze_generation",
    "apply_preset", "attest", "build_evalpack", "build_oracle_report", "check",
    "check_quality", "coherence_audit", "conformance_preview",
    "create_conditional_generator", "decode_json_columns", "detect_column_assets",
    "detect_locale", "detect_locale_from_story", "enrich_from_kaggle", "enrich_text",
    "explain", "fidelity_report", "fingerprint", "from_ddl", "from_dict_schema",
    "from_django", "generate", "generate_diff", "generate_documents",
    "generate_from_schema", "generate_more", "generate_stream", "generate_timeseries",
    "generate_with_profile", "generator", "get_locale_pack", "get_profile",
    "ingest_csv_vocab", "install_capsule", "json_schema", "kaggle_find", "kaggle_status",
    "list_document_templates", "list_profiles", "list_templates", "load_recipe",
    "load_registry_capsule", "load_tables_from_db", "load_template", "load_yaml_schema",
    "mimic", "parse", "prepare_hub_release", "preview", "privacy_report", "process_audit",
    "publish_to_hub", "realism_report", "register_generator", "registry_names",
    "save_yaml_schema", "schema_from_db", "schema_from_sqlalchemy", "seed_database",
    "seed_database_sqlalchemy", "seed_from_sqlalchemy_models", "simulate_process", "solve",
    "spark", "story_audit", "to_arrow", "to_duckdb", "to_jsonl", "to_parquet", "to_polars",
    "to_seed_sql", "to_sql", "to_xes", "validate_csv", "validate_data", "validate_domain",
    "validate_schema", "validate_vocabulary", "verify_integrity",
})


def _forget(name: str) -> None:
    """Drop a cached top-level binding so the next read resolves it afresh."""
    sys.modules["misata"].__dict__.pop(name, None)
    misata._WARNED.discard(name)


def test_all_is_the_core():
    assert misata.__all__ == list(CORE)
    assert len(CORE) <= 35
    assert len(set(CORE)) == len(CORE)


def test_tiers_are_disjoint():
    assert not set(CORE) & set(EXPERIMENTAL)
    assert not set(CORE) & set(INTERNAL)
    assert not set(EXPERIMENTAL) & set(INTERNAL)


def test_every_former_export_keeps_a_tier():
    assert len(_FORMER) == 193
    assert _FORMER <= set(CORE) | set(EXPERIMENTAL) | set(INTERNAL)


def test_core_is_the_lazy_table_and_the_functions_defined_in_the_package():
    defined = {name for name, value in vars(misata).items()
               if isinstance(value, types.FunctionType) and value.__module__ == "misata"
               and not name.startswith("_")}
    assert set(misata._LAZY) | defined == set(CORE)


def test_spec_overrides_hold():
    for name in ("mimic", "from_django", "solve", "generate_diff"):
        assert name in EXPERIMENTAL
    for name in ("from_dict_schema", "load_yaml_schema", "register_generator"):
        assert name in INTERNAL
    for name in ("load_schema", "SentenceResult", "InfeasibleSchema"):
        assert name in CORE


def test_experimental_all_is_the_experimental_tier():
    experimental = importlib.import_module("misata.experimental")
    assert experimental.__all__ == sorted(EXPERIMENTAL)
    for name in experimental.__all__:
        assert getattr(experimental, name) is not None


def _type_checking_imports(path: Path) -> dict:
    """Name -> (module, attribute) for every import under ``if TYPE_CHECKING:``."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    block = next(node for node in tree.body
                 if isinstance(node, ast.If) and isinstance(node.test, ast.Name)
                 and node.test.id == "TYPE_CHECKING")
    imports = {}
    for node in block.body:
        assert isinstance(node, ast.ImportFrom)
        for alias in node.names:
            imports[alias.asname or alias.name] = (node.module, alias.name)
    return imports


def test_experimental_type_checking_block_mirrors_the_tier():
    path = Path(misata.__file__).parent / "experimental.py"
    assert _type_checking_imports(path) == EXPERIMENTAL


def test_experimental_all_is_a_literal():
    path = Path(misata.__file__).parent / "experimental.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    assigned = next(node.value for node in tree.body if isinstance(node, ast.Assign)
                    and any(getattr(t, "id", None) == "__all__" for t in node.targets))
    assert ast.literal_eval(assigned) == sorted(EXPERIMENTAL)


@pytest.mark.parametrize("name", _MOVED_EXPERIMENTAL)
def test_experimental_name_moves_with_a_warning(name):
    _forget(name)
    with pytest.warns(MisataDeprecationWarning, match=rf"misata\.experimental\.{name}\b"):
        top = getattr(misata, name)
    assert top is getattr(importlib.import_module("misata.experimental"), name)


@pytest.mark.parametrize("name", sorted(INTERNAL))
def test_internal_name_moves_with_a_warning(name):
    module, attribute = INTERNAL[name]
    _forget(name)
    with pytest.warns(MisataDeprecationWarning, match=re.escape(module) + "$"):
        top = getattr(misata, name)
    assert top is getattr(importlib.import_module(module), attribute)


@pytest.mark.parametrize("name", sorted(misata._MOVED))
def test_the_warning_names_an_attribute_that_exists(name):
    _forget(name)
    with pytest.warns(MisataDeprecationWarning) as record:
        getattr(misata, name)
    remedy = str(record[0].message).split("; ", 1)[1]
    experimental = re.fullmatch(r"use misata\.experimental\.(\w+)", remedy)
    if experimental:
        module, attribute = "misata.experimental", experimental.group(1)
    else:
        found = re.fullmatch(r"import (?:it|(\w+)) from ([\w.]+)", remedy)
        assert found, remedy
        module, attribute = found.group(2), found.group(1) or name
    assert getattr(importlib.import_module(module), attribute) is getattr(misata, name)


def test_a_renamed_internal_name_says_what_to_import():
    _forget("ingest_csv_vocab")
    with pytest.warns(MisataDeprecationWarning, match="import ingest_csv from misata.kaggle_integration$"):
        misata.ingest_csv_vocab  # noqa: B018


def test_from_import_of_a_moved_name_warns():
    _forget("mimic")
    namespace: dict = {}
    with pytest.warns(MisataDeprecationWarning, match="misata.experimental.mimic"):
        exec("from misata import mimic", namespace)
    assert namespace["mimic"] is misata.experimental.mimic


def test_warning_message_names_the_new_home():
    _forget("to_parquet")
    _forget("DataSimulator")
    with pytest.warns(MisataDeprecationWarning) as record:
        misata.to_parquet  # noqa: B018
        misata.DataSimulator  # noqa: B018
    assert [str(w.message) for w in record] == [
        "misata.to_parquet is deprecated at the top level; use misata.experimental.to_parquet",
        "misata.DataSimulator is deprecated at the top level; import it from misata.simulator",
    ]


def test_an_error_filter_raises_on_every_read():
    _forget("preview")
    with warnings.catch_warnings():
        warnings.simplefilter("error", MisataDeprecationWarning)
        for _ in range(2):
            with pytest.raises(MisataDeprecationWarning):
                misata.preview  # noqa: B018
    assert "preview" not in misata.__dict__


def test_importing_a_moved_submodule_keeps_the_warning():
    code = (
        "import warnings\n"
        "import misata.solve\n"
        "import misata\n"
        "assert 'solve' not in misata.__dict__\n"
        "with warnings.catch_warnings(record=True) as caught:\n"
        "    warnings.simplefilter('always')\n"
        "    solve = misata.solve\n"
        "assert callable(solve) and solve is misata.experimental.solve\n"
        "assert [str(w.message) for w in caught] == ['misata.solve is deprecated at the top level; "
        "use misata.experimental.solve']\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_moved_one_liners_pickle_under_their_public_home():
    experimental = importlib.import_module("misata.experimental")
    for name in ("preview", "generate_more", "enrich_text", "generate_diff"):
        function = getattr(experimental, name)
        assert function.__module__ == "misata.experimental"
        assert pickle.loads(pickle.dumps(function)) is function
    legacy = pickle.dumps(experimental.preview, protocol=0).replace(
        b"misata.experimental\n", b"misata\n")
    assert legacy == b"cmisata\npreview\np0\n."
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", MisataDeprecationWarning)
        assert pickle.loads(legacy) is experimental.preview


def test_warns_once_per_name():
    _forget("generate_more")
    with pytest.warns(MisataDeprecationWarning):
        first = misata.generate_more
    sys.modules["misata"].__dict__.pop("generate_more")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert misata.generate_more is first


def test_core_names_do_not_warn():
    code = (
        "import warnings\n"
        "warnings.simplefilter('error')\n"
        "import misata\n"
        "for name in misata.__all__:\n"
        "    assert getattr(misata, name) is not None, name\n"
        "from misata import *\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_submodules_do_not_warn():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert isinstance(misata.spark, types.ModuleType)
        assert isinstance(misata.errors, types.ModuleType)
        assert isinstance(misata.experimental, types.ModuleType)
    assert misata.experimental.spark is misata.spark


def test_core_errors_are_the_errors_module_classes():
    errors = importlib.import_module("misata.errors")
    for name in ("MisataError", "MisataWarning", "SchemaValidationError", "InfeasibleSchema",
                 "ConformanceWarning", "AttestationError"):
        assert getattr(misata, name) is getattr(errors, name)


def test_sentence_result_is_the_generate_return_type():
    from misata.interpretation import SentenceResult
    assert misata.SentenceResult is SentenceResult


def test_dir_lists_core_and_submodules_only():
    importlib.import_module("misata.schema")
    listed = set(dir(misata))
    assert set(CORE) <= listed
    assert {"experimental", "errors", "schema"} <= listed
    assert not listed & (set(EXPERIMENTAL) - _SUBMODULES)
    assert not listed & set(INTERNAL)
    assert not {name for name in listed if name.startswith("_") and not name.startswith("__")}


def test_dir_imports_nothing():
    code = (
        "import json, sys, misata\n"
        "before = set(sys.modules)\n"
        "dir(misata)\n"
        "print(json.dumps(sorted(set(sys.modules) - before)))\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert json.loads(done.stdout) == []


def test_introspection_works_without_optional_extras():
    code = (
        "import sys\n"
        "sys.modules['fastapi'] = None\n"
        "import inspect, pydoc, warnings\n"
        "warnings.simplefilter('error', DeprecationWarning)\n"
        "import misata, misata.experimental\n"
        "assert dict(inspect.getmembers(misata))['generate'] is misata.generate\n"
        "assert 'generate_from_schema' in pydoc.render_doc(misata)\n"
        "assert 'misata.api' not in sys.modules\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_experimental_dir_is_its_names_and_dunders():
    listed = dir(misata.experimental)
    assert set(misata.experimental.__all__) <= set(listed)
    assert all(name in misata.experimental.__all__ or name.startswith("__") for name in listed)


def test_experimental_unknown_name_is_an_attribute_error():
    with pytest.raises(AttributeError, match="no_such_name"):
        misata.experimental.no_such_name  # noqa: B018


# ---------------------------------------------------------------------------
# load_schema
# ---------------------------------------------------------------------------

_DICT_SCHEMA = {
    "__seed__": 7,
    "customers": {
        "__rows__": 20,
        "id": {"type": "integer", "primary_key": True},
        "tier": {"type": "string", "enum": ["free", "pro"]},
    },
    "orders": {
        "__rows__": 50,
        "id": {"type": "integer", "primary_key": True},
        "customer_id": {"type": "foreign_key", "foreign_key": {"table": "customers", "column": "id"}},
        "amount": {"type": "float", "min": 1, "max": 500},
    },
}

_YAML = """\
name: shop
seed: 7
tables:
  customers:
    rows: 20
    columns:
      id: {type: int, unique: true}
      tier: {type: categorical, choices: [free, pro]}
"""

_DDL = """\
CREATE TABLE customers (id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE);
CREATE TABLE orders (id INTEGER PRIMARY KEY,
                     customer_id INTEGER NOT NULL REFERENCES customers(id));
"""


def test_load_schema_reads_a_dict_like_its_json_file(tmp_path):
    from misata.schema import SchemaConfig
    path = tmp_path / "schema.json"
    path.write_text(json.dumps(_DICT_SCHEMA), encoding="utf-8")
    from_dict = misata.load_schema(_DICT_SCHEMA)
    from_file = misata.load_schema(path)
    assert isinstance(from_dict, SchemaConfig)
    assert from_dict.spec_json() == from_file.spec_json()
    assert from_dict.seed == 7


def test_load_schema_reads_yaml_from_a_path_or_a_mapping(tmp_path):
    import yaml

    from misata.yaml_schema import load_schema_file
    path = tmp_path / "shop.yaml"
    path.write_text(_YAML, encoding="utf-8")
    expected = load_schema_file(path).spec_json()
    assert misata.load_schema(str(path)).spec_json() == expected
    assert misata.load_schema(yaml.safe_load(_YAML)).spec_json() == expected


def test_load_schema_reads_sql_ddl(tmp_path):
    path = tmp_path / "shop.sql"
    path.write_text(_DDL, encoding="utf-8")
    schema = misata.load_schema(path, seed=3, rows=40)
    expected = misata.from_ddl(_DDL, default_rows=40)
    expected.name, expected.seed = "shop", 3
    assert schema.spec_json() == expected.spec_json()


def test_load_schema_passes_a_schema_config_through(tmp_path):
    schema = misata.load_schema(_DICT_SCHEMA)
    assert misata.load_schema(schema) is schema
    reseeded = misata.load_schema(schema, seed=99)
    assert reseeded is not schema and reseeded.seed == 99 and schema.seed == 7
    assert reseeded.model_copy(update={"seed": 7}).spec_json() == schema.spec_json()


def test_load_schema_applies_seed_and_rows_to_a_dict():
    schema = misata.load_schema({"users": {"id": {"type": "integer", "primary_key": True}}},
                                seed=5, rows=12)
    assert schema.seed == 5
    assert schema.tables[0].row_count == 12


def test_load_schema_rejects_other_types():
    with pytest.raises(TypeError, match="load_schema"):
        misata.load_schema(42)  # type: ignore[arg-type]


def test_a_name_that_never_lived_at_the_root_is_not_resolved_there():
    assert NOT_AT_ROOT <= set(EXPERIMENTAL)
    for name in NOT_AT_ROOT:
        assert not hasattr(misata, name), name
        assert getattr(misata.experimental, name) is not None
