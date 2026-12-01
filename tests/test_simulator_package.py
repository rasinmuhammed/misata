"""``misata.simulator`` is a package whose import surface matches the single module it replaced.

Every name the module exposed still imports from ``misata.simulator``, the
classes and functions it defined keep ``misata.simulator`` as their
``__module__``, and pickles written by the single module (the fixtures under
``tests/fixtures/simulator_pickles``, described by its ``versions.json``)
load against the package.
"""

import importlib
import inspect
import json
import pickle
import types
from pathlib import Path

import pytest

import misata.simulator as simulator
from misata.schema import SchemaConfig

FIXTURES = Path(__file__).parent / "fixtures" / "simulator_pickles"

# ``dir(misata.simulator)`` of the single module, dunders excluded.
SINGLE_MODULE_NAMES = (
    "Any", "AssetStore", "Callable", "Column", "ConformanceWarning", "DataSimulator",
    "Dict", "EntityCoherenceEngine", "FactEngine", "GenerationPlanner",
    "GenerationResult", "Iterable", "List", "MisataError", "NS_PER_DAY",
    "NoiseInjector", "Optional", "RealisticTextGenerator", "Relationship",
    "ReservoirTableSampler", "ScenarioEvent", "SchemaConfig",
    "SemanticVocabularyGenerator", "StockFlowFee", "StockFlowIdentity",
    "StreamingDataValidator", "TemporalDensityMap", "TextGenerator", "Tuple",
    "WorkflowEngine", "_BOOL_COMMON_TRUE", "_BOOL_LOW_TRUE", "_BOOL_RARE_TRUE",
    "_BufferPlan", "_COUNT_TOKENS", "_Eligibility", "_MISSING", "_MONETARY_TOKENS",
    "_NAT", "_PARENT_OWNED_ATTRS", "_ParentSpans", "_Pins", "_REFERENCE_TABLE_RE",
    "_TEMPLATE_PLACEHOLDER_RE", "_UNDATED", "_boolean_base_rate", "_causal_start",
    "_datetime_range_ns", "_draw_right_skewed", "_end_map", "_first_ns",
    "_has_negative_zero", "_in_force", "_is_count_name", "_is_monetary_name",
    "_lognormal_mu_sigma", "_ns_of", "_null_column", "_parent_match",
    "_prefix_draw", "_reachable_first", "_truncate_text", "_warn_latest_misses",
    "_with_rules_compiled", "apply_domain_priors", "apply_realism_rules",
    "build_generation_report_bundle", "dataclass", "defaultdict", "deque",
    "end_is_whole_day", "field", "gap_followers", "largest_remainder_split", "math",
    "np", "os", "pd", "re", "resolve_inherits_curve_from", "round_half_up",
    "rows_matching", "warn", "zlib",
)

# The classes and functions the single module defined itself.
DEFINED_CLASSES = ("DataSimulator", "GenerationResult", "_BufferPlan", "_ParentSpans", "_Pins")
DEFINED_FUNCTIONS = (
    "_boolean_base_rate", "_causal_start", "_datetime_range_ns", "_draw_right_skewed",
    "_end_map", "_first_ns", "_has_negative_zero", "_in_force", "_is_count_name",
    "_is_monetary_name", "_lognormal_mu_sigma", "_ns_of", "_null_column",
    "_prefix_draw", "_reachable_first", "_truncate_text", "_warn_latest_misses",
    "_with_rules_compiled", "largest_remainder_split", "round_half_up",
)


def _load(name: str):
    """Unpickle a fixture, skipping when only a third-party library cannot read it.

    The simulator pickles carry Faker, numpy and pandas objects whose pickled
    form is tied to the versions in ``versions.json``. A failure that names
    misata is a broken import path and fails the test; any other failure means
    this environment's third-party versions differ from the fixture's.
    """
    data = (FIXTURES / f"{name}.pkl").read_bytes()
    try:
        return pickle.loads(data)
    except Exception as exc:  # noqa: BLE001 - classified below
        if "misata" in f"{type(exc).__name__}: {exc}":
            raise
        versions = json.loads((FIXTURES / "versions.json").read_text())
        pytest.skip(f"{name}.pkl was written with {versions}; this environment "
                    f"cannot read its third-party objects: {exc!r}")


def test_simulator_is_a_package():
    assert isinstance(simulator, types.ModuleType)
    assert hasattr(simulator, "__path__")
    assert Path(simulator.__file__).name == "__init__.py"


@pytest.mark.parametrize("name", SINGLE_MODULE_NAMES)
def test_every_single_module_name_still_imports(name):
    module = importlib.import_module("misata.simulator")
    assert hasattr(module, name)
    namespace: dict = {}
    exec(f"from misata.simulator import {name}", namespace)
    assert namespace[name] is getattr(module, name)


@pytest.mark.parametrize("name", DEFINED_CLASSES + DEFINED_FUNCTIONS)
def test_defined_names_keep_their_module(name):
    obj = getattr(simulator, name)
    assert inspect.isclass(obj) or inspect.isfunction(obj)
    assert obj.__module__ == "misata.simulator"


def test_data_simulator_module():
    from misata.simulator import DataSimulator

    assert DataSimulator.__module__ == "misata.simulator"
    assert DataSimulator.__qualname__ == "DataSimulator"


def test_references_pickled_by_the_single_module_resolve():
    references = pickle.loads((FIXTURES / "references.pkl").read_bytes())
    assert set(references) == set(DEFINED_CLASSES + DEFINED_FUNCTIONS)
    for name, obj in references.items():
        assert obj is getattr(simulator, name)


def test_schema_config_pickle_loads():
    config = _load("schema_config")
    assert isinstance(config, SchemaConfig)
    assert [t.name for t in config.tables] == ["users", "orders"]
    assert config.seed == 42


def test_generation_result_pickle_loads():
    result = _load("generation_result")
    assert type(result) is simulator.GenerationResult
    assert set(result.tables) == {"users", "orders"}
    assert len(result.tables["orders"]) == 50
    assert result.validation_report is not None


def test_data_simulator_pickle_loads_and_generates():
    sim = _load("data_simulator")
    assert type(sim) is simulator.DataSimulator
    assert isinstance(sim.config, SchemaConfig)
    tables: dict = {}
    for table, batch in sim.generate_all():
        tables[table] = tables.get(table, 0) + len(batch)
    assert tables == {"users": 20, "orders": 50}


FOREIGN_KEY_METHODS = (
    "_eligibility_follows", "_get_parent_ids", "_relationship_key", "_record_coverage",
    "_child_effective_time", "_temporal_eligible_fk", "_parent_spans",
    "_draw_in_partition", "_parent_end_ns", "_draw_in_force", "_partitioned_fk",
    "_fk_popularity_weights", "_first_child_unplaced", "_place_first_children",
    "_ensure_min_children", "_refuse_conditional_capacity", "_coverage_minimum",
    "_covered_parents", "_reassign_rows", "_partitions_downstream", "_unique_fk",
    "_generate_self_referential_fk", "_default_popularity_sigma",
)


def test_foreign_keys_live_in_their_mixin():
    from misata.simulator.foreign_keys import ForeignKeysMixin

    assert issubclass(simulator.DataSimulator, ForeignKeysMixin)
    for name in FOREIGN_KEY_METHODS:
        assert name in vars(ForeignKeysMixin), name
        assert name not in vars(simulator.DataSimulator), name
        assert getattr(simulator.DataSimulator, name) is getattr(ForeignKeysMixin, name)


def _complexity_findings(path: Path) -> list:
    """Functions under ``path`` whose cyclomatic complexity exceeds 15, as ruff reports them."""
    import subprocess
    import sys

    pytest.importorskip("ruff")
    done = subprocess.run(
        [sys.executable, "-m", "ruff", "check", str(path), "--isolated",
         "--select", "C901", "--config", "lint.mccabe.max-complexity=15",
         "--output-format", "json", "--exit-zero"],
        capture_output=True, text=True, check=True)
    return [f["message"] for f in json.loads(done.stdout or "[]")]


def test_column_generation_is_split_into_simple_functions():
    package = Path(simulator.__file__).parent
    per_type = [p for p in sorted((package / "columns").glob("*.py")) if p.name != "shared.py"]
    assert [m for p in per_type for m in _complexity_findings(p)] == []
    assert not [m for m in _complexity_findings(package) if "`_generate_column_raw`" in m]


def test_every_simulator_module_stays_readable():
    package = Path(simulator.__file__).parent
    sizes = {str(p.relative_to(package)): len(p.read_text(encoding="utf-8").splitlines())
             for p in package.rglob("*.py")}
    assert {name: lines for name, lines in sizes.items() if lines >= 1500} == {}
