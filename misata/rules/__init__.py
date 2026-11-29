"""Named, versioned domain rules defined as data.

Rules ship in YAML packs under ``misata/rules/packs``. ``get_rule`` resolves a
rule id against them, ``rule_catalog`` lists what each binds and takes, and
``load_pack`` reads any pack file.
"""

from misata.rules.loader import builtin_packs, get_rule, load_pack, rule_catalog
from misata.rules.model import (
    ColumnType,
    EnforceEntry,
    EnforceKind,
    ParamKind,
    ParamSpec,
    RoleKind,
    RoleSpec,
    Rule,
    RuleError,
    RuleFixture,
    RulePack,
)

__all__ = [
    "ColumnType",
    "EnforceEntry",
    "EnforceKind",
    "ParamKind",
    "ParamSpec",
    "RoleKind",
    "RoleSpec",
    "Rule",
    "RuleError",
    "RuleFixture",
    "RulePack",
    "builtin_packs",
    "get_rule",
    "load_pack",
    "rule_catalog",
]
