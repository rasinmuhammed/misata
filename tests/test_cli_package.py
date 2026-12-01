"""``misata.cli`` is a package of command modules that keeps its import surface.

Every name ``misata.cli`` exposed as a single module is pinned below and must
still import from the package, the command line must keep its entry points,
and no command module may grow past the size that made the split worthwhile.
"""

from __future__ import annotations

import subprocess
import sys
from importlib.metadata import entry_points
from pathlib import Path

import click
import pytest

import misata.cli as cli

ROOT = Path(__file__).resolve().parent.parent
PACKAGE_DIR = ROOT / "misata" / "cli"
MAX_MODULE_LINES = 1200

PINNED_NAMES = (
    "Any", "AuditLogger", "Console", "DataSimulator", "Dict", "EXIT_FAILED", "EXIT_OK",
    "EXIT_REFUSED", "EXIT_USAGE", "List", "MISATA_YAML_TEMPLATE", "MisataGroup", "Optional",
    "Panel", "Path", "Progress", "RecipeSpec", "RichTable", "RunManifest", "SUGGESTION_HEADER",
    "ScenarioEvent", "SchemaConfig", "ScriptGenerator", "SentenceCheck", "SpinnerColumn",
    "StoryParser", "TYPE_CHECKING", "TextColumn", "Tuple", "_apply_scenario_file",
    "_attestation_data", "_generate_tables", "_load_schema", "_load_yaml_or_json", "_open_sink",
    "_prune_config_for_skip", "_require_sentence_for_strict", "_resolve_recipe_schema",
    "_role_text", "_rule_pack_source", "_run_check", "_seed_generated",
    "_serialize_quality_report", "_serialize_validation_report", "_show_interpretation",
    "_studio_hint", "_write_json", "attest_cmd", "audit_cmd", "build_oracle_report",
    "capsule_create", "capsule_group", "capsule_install", "capsule_registry_list",
    "capsule_show", "check_cmd", "check_quality", "click", "console", "dbt_fixture_cmd",
    "dbt_mutate_cmd", "dbt_seed_cmd", "dbt_unit_test_cmd", "emit", "evalpack_cmd", "examples",
    "explain_cmd", "fail", "generate", "graph", "init", "json", "json_mode", "lint_cmd",
    "load_recipe", "load_tables_from_db", "load_yaml_schema", "main", "mcp_group",
    "mcp_install", "mcp_run", "mcp_status", "mimic", "np", "os", "parse",
    "parsed_interpretation", "pd", "print_banner", "prisma_seed_cmd", "provenance_cmd",
    "publish_cmd", "quality_cmd", "realism_cmd", "recipe", "recipe_init", "recipe_run",
    "rules_group", "rules_list", "rules_suggest", "rules_validate", "sandbox_cmd",
    "save_recipe", "save_yaml_schema", "schema_cmd", "seed_cmd", "seed_database", "serve",
    "solve_cmd", "studio", "synth_import_cmd", "sys", "template", "templates_list", "time",
    "utc_now", "validate_cmd", "validate_data", "validate_data_cmd", "yaml",
)

HELP_ORDER = (
    "attest", "audit", "capsule", "check", "dbt-fixture", "dbt-known-answer", "dbt-mutate",
    "dbt-seed",
    "dbt-unit-test", "evalpack", "examples", "explain", "generate", "graph", "init", "lint",
    "mcp", "mimic", "parse", "prisma-seed", "provenance", "publish", "quality", "realism",
    "recipe", "rules", "sandbox", "schema", "seed", "serve", "solve", "studio",
    "synth-import", "template", "templates-list", "validate", "validate-data",
)

COMMAND_MODULES = (
    "_common", "generation", "recipes", "verify", "database", "dbt", "rules", "capsule",
    "publish", "servers",
)


@pytest.mark.parametrize("name", PINNED_NAMES)
def test_pinned_name_still_imports(name):
    namespace = {}
    exec(f"from misata.cli import {name}", namespace)
    assert namespace[name] is getattr(cli, name)


def test_cli_is_a_package_of_command_modules():
    assert hasattr(cli, "__path__"), "misata.cli should be a package"
    present = {path.stem for path in PACKAGE_DIR.glob("*.py")}
    assert set(COMMAND_MODULES) <= present


def test_every_module_stays_under_the_size_limit():
    modules = sorted(PACKAGE_DIR.glob("*.py"))
    assert modules
    sizes = {path.name: len(path.read_text(encoding="utf-8").splitlines()) for path in modules}
    assert {name: n for name, n in sizes.items() if n >= MAX_MODULE_LINES} == {}


def test_exported_commands_are_the_registered_ones():
    for name in HELP_ORDER:
        command = cli.main.commands[name]
        assert getattr(cli, command.callback.__name__) is command


def test_help_lists_commands_in_the_same_order():
    assert tuple(cli.main.list_commands(click.Context(cli.main))) == HELP_ORDER


def test_python_dash_m_runs_the_cli():
    done = subprocess.run([sys.executable, "-m", "misata.cli", "--help"],
                          capture_output=True, text=True, cwd=ROOT, timeout=120)
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("Usage: python -m misata.cli [OPTIONS] COMMAND [ARGS]...")
    listed = [line.split()[0] for line in done.stdout.split("Commands:\n", 1)[1].splitlines()
              if line.startswith("  ") and not line.startswith("   ")]
    assert tuple(listed) == HELP_ORDER


def test_console_script_resolves_to_main():
    (script,) = entry_points(group="console_scripts", name="misata")
    assert script.value == "misata.cli:main"
    assert script.load() is cli.main
