"""Command-line interface for Misata.

:data:`main` is the ``misata`` command group. Each command lives in the module
for its family (generation, recipes, verification, databases, dbt, capsules,
rules, publishing and servers); importing this package registers all of them.
The names below stay importable from ``misata.cli`` so scripts and tests that
reach for a command or helper keep working.
"""

import json
import os
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

import click
import numpy as np
import pandas as pd
import yaml
from rich.console import Console
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table as RichTable

from misata import SchemaConfig
from misata.audit import AuditLogger
from misata.cli._common import (
    _apply_scenario_file as _apply_scenario_file,
)
from misata.cli._common import (
    _attestation_data as _attestation_data,
)
from misata.cli._common import (
    _generate_tables as _generate_tables,
)
from misata.cli._common import (
    _load_schema as _load_schema,
)
from misata.cli._common import (
    _load_yaml_or_json as _load_yaml_or_json,
)
from misata.cli._common import (
    _open_sink as _open_sink,
)
from misata.cli._common import (
    _serialize_quality_report as _serialize_quality_report,
)
from misata.cli._common import (
    _serialize_validation_report as _serialize_validation_report,
)
from misata.cli._common import (
    _write_json as _write_json,
)
from misata.cli._common import (
    console,
    main,
    print_banner,
)
from misata.cli.capsule import (
    capsule_create,
    capsule_group,
    capsule_install,
    capsule_registry_list,
    capsule_show,
)
from misata.cli.database import (
    _prune_config_for_skip as _prune_config_for_skip,
)
from misata.cli.database import (
    prisma_seed_cmd,
    sandbox_cmd,
    schema_cmd,
    seed_cmd,
    synth_import_cmd,
)
from misata.cli.dbt import (
    dbt_fixture_cmd,
    dbt_known_answer_cmd,
    dbt_mutate_cmd,
    dbt_seed_cmd,
    dbt_unit_test_cmd,
)
from misata.cli.generation import (
    _require_sentence_for_strict as _require_sentence_for_strict,
)
from misata.cli.generation import (
    _seed_generated as _seed_generated,
)
from misata.cli.generation import (
    _show_interpretation as _show_interpretation,
)
from misata.cli.generation import (
    _studio_hint as _studio_hint,
)
from misata.cli.generation import (
    examples,
    generate,
    graph,
    init,
    mimic,
    parse,
    template,
    templates_list,
)
from misata.cli.publish import evalpack_cmd, publish_cmd, solve_cmd
from misata.cli.recipes import (
    _resolve_recipe_schema as _resolve_recipe_schema,
)
from misata.cli.recipes import (
    recipe,
    recipe_init,
    recipe_run,
)
from misata.cli.rules import (
    SUGGESTION_HEADER,
    rules_group,
    rules_list,
    rules_suggest,
    rules_validate,
)
from misata.cli.rules import (
    _role_text as _role_text,
)
from misata.cli.rules import (
    _rule_pack_source as _rule_pack_source,
)
from misata.cli.servers import mcp_group, mcp_install, mcp_run, mcp_status, serve, studio
from misata.cli.verify import (
    _run_check as _run_check,
)
from misata.cli.verify import (
    attest_cmd,
    audit_cmd,
    check_cmd,
    explain_cmd,
    lint_cmd,
    provenance_cmd,
    quality_cmd,
    realism_cmd,
    validate_cmd,
    validate_data_cmd,
)
from misata.cli_interpretation import SentenceCheck, parsed_interpretation
from misata.cli_output import (
    EXIT_FAILED,
    EXIT_OK,
    EXIT_REFUSED,
    EXIT_USAGE,
    MisataGroup,
    emit,
    fail,
    json_mode,
)
from misata.codegen import ScriptGenerator
from misata.db import load_tables_from_db, seed_database
from misata.quality import check_quality
from misata.recipes import RecipeSpec, RunManifest, load_recipe, save_recipe, utc_now
from misata.reporting import build_oracle_report
from misata.schema import ScenarioEvent
from misata.simulator import DataSimulator
from misata.story_parser import StoryParser
from misata.validation import validate_data
from misata.yaml_schema import MISATA_YAML_TEMPLATE, load_yaml_schema, save_yaml_schema

__all__ = [
    "Any", "AuditLogger", "Console", "DataSimulator", "Dict", "EXIT_FAILED", "EXIT_OK",
    "EXIT_REFUSED", "EXIT_USAGE", "List", "MISATA_YAML_TEMPLATE", "MisataGroup", "Optional",
    "Panel", "Path", "Progress", "RecipeSpec", "RichTable", "RunManifest", "SUGGESTION_HEADER",
    "ScenarioEvent", "SchemaConfig", "ScriptGenerator", "SentenceCheck", "SpinnerColumn",
    "StoryParser", "TYPE_CHECKING", "TextColumn", "Tuple", "attest_cmd", "audit_cmd",
    "build_oracle_report", "capsule_create", "capsule_group", "capsule_install",
    "capsule_registry_list", "capsule_show", "check_cmd", "check_quality", "click", "console",
    "dbt_fixture_cmd", "dbt_known_answer_cmd", "dbt_mutate_cmd", "dbt_seed_cmd",
    "dbt_unit_test_cmd", "emit",
    "evalpack_cmd", "examples", "explain_cmd", "fail", "generate", "graph", "init", "json",
    "json_mode", "lint_cmd", "load_recipe", "load_tables_from_db", "load_yaml_schema", "main",
    "mcp_group", "mcp_install", "mcp_run", "mcp_status", "mimic", "np", "os", "parse",
    "parsed_interpretation", "pd", "print_banner", "prisma_seed_cmd", "provenance_cmd",
    "publish_cmd", "quality_cmd", "realism_cmd", "recipe", "recipe_init", "recipe_run",
    "rules_group", "rules_list", "rules_suggest", "rules_validate", "sandbox_cmd",
    "save_recipe", "save_yaml_schema", "schema_cmd", "seed_cmd", "seed_database", "serve",
    "solve_cmd", "studio", "synth_import_cmd", "sys", "template", "templates_list", "time",
    "utc_now", "validate_cmd", "validate_data", "validate_data_cmd", "yaml",
]
